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
                                       "t/test_two.py": TWO})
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
    project = Project(work / "only", TOML + QUEUE + 'select = "only"\n')
    found = project.gates()
    check("only: the first time nothing is known, so every test runs", sorted(project.told("ran").split()) == ["one", "two"]
          and found["failures"] == [], found)
    check("only: a test started by the gate does not see the key", project.told("keys") == "-")
    check("only: the whole-gate command is not run besides", project.told("seen") == "|")
    found = project.gates()
    check("only: the same code again runs nothing", project.told("ran") == "" and found["failures"] == [], found)
    check("only: what was skipped is told, with the reason", found["err"].count("  skipped t/test_") == 2, found["err"])
    commit(project.repo, {"a.txt": "changed"})
    found = project.gates()
    check("only: a change runs the test that reads it, and no other", project.told("ran") == "one ", found)
    commit(project.repo, {"t/test_new.py": RAN % "new"})
    project.gates()
    check("only: a test nobody has seen runs", "new" in project.told("ran"))
    (project.repo / "a.txt").unlink()
    found = project.gates()
    check("only: a deleted file fails the test that needs it", len(found["failures"]) == 1
          and "t/test_one.py" in found["failures"][0] and "FileNotFoundError" in found["failures"][0], found)
    git(project.repo, "checkout", "-q", "a.txt")
    project.told("ran")

    for key, word in ((None, "not set"), ("", "empty"), ("short", "shorter than 32")):
        found = project.gates(key)
        told = [line for line in found["err"].splitlines() if KEY_NAME in line]
        check(f"no usable key ({word}): one line says so and how to set it", len(told) == 1 and word in told[0]
              and "openssl rand" in told[0] and (not key or key + " " not in told[0].replace("shorter", "")), found["err"])
        check(f"no usable key ({word}): the whole gate runs", found["failures"] == [] and project.told("ran") == "", found)

    first = Project(work / "first", TOML + QUEUE + 'select = "first"\njobs = 1\n')
    first.gates()
    first.told("ran")
    commit(first.repo, {"b.txt": "changed"})
    first.gates()
    check("first: every test runs, the affected one first", first.told("ran") == "two one ")

    reuse = Project(work / "reuse", TOML + QUEUE + "reuse = true\n")
    reuse.gates()
    reuse.told("ran")
    reuse.gates()
    check("reuse: exactly the same code is not run again", reuse.told("ran") == "")
    commit(reuse.repo, {"c.txt": "read by no test"})
    reuse.gates()
    check("reuse alone: any other code runs everything", sorted(reuse.told("ran").split()) == ["one", "two"])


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

    project = Project(work / "nothing", TOML + QUEUE.replace("t/test_", "nowhere/") + 'select = "only"\n')
    found = project.gates()
    check("no test file at all is not a pass", len(found["failures"]) == 1 and "nothing ran" in found["failures"][0], found)

    project = Project(work / "expect", TOML + QUEUE + 'select = "only"\n[done.expect]\ntests = "whole gate ran"\n')
    found = project.gates()
    check("a gate with [done.expect] runs whole, and says so", found["failures"] == [] and "runs whole" in found["err"]
          and project.told("ran") == "", found)

    project = Project(work / "other", TOML + QUEUE + 'select = "only"\ngate = "unit"\n')
    found = project.gates()
    check("a gate [queue] does not name runs whole", found["failures"] == [] and project.told("ran") == "", found)

    project = Project(work / "slow", TOML + QUEUE + 'select = "only"\ntimeout_s = 1\n')
    write(project.repo, {"t/test_one.py": "import time\ntime.sleep(60)\n"})
    found = project.gates()
    check("a test over its time limit fails the gate", len(found["failures"]) == 1 and "time limit" in found["failures"][0],
          found)


def body(work: Path) -> None:
    as_today(work / "today")
    chosen(work / "chosen")
    refused(work / "refused")


if __name__ == "__main__":
    sys.exit(run("queue-gates-", body, totals))
