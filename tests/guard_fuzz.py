#!/usr/bin/env python3
"""Compares the fast hook program (fast/) with the Python hooks on generated and recorded commands.

    python3 tests/guard_fuzz.py reader <binary> [seed] [count]
    python3 tests/guard_fuzz.py hooks <binary> [seed] [count]
    python3 tests/guard_fuzz.py planted [seed] [count]
    python3 tests/guard_fuzz.py planted-reader <seed> [count]
    python3 tests/guard_fuzz.py suite <binary> [test file ...]
    python3 tests/guard_fuzz.py record

`record` is for a change of a Python rule: the fast program hands every call over until its list of rule files
(fast/rules.txt) is written again, and `record` writes it only when a program built with the new list allows
nothing Python refuses. Give a new rule its test first: `record` asks the commands of the tests too.

test_guard_fast.py runs a small part of it; run_all's glob does not match this file. The rule it
checks: what the fast program answers itself is what Python answers, and it may hand over anything.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import types
from collections import Counter
from pathlib import Path

from guard_cases import PLUGIN, Project, hook_call
from guard_fixed import Settings, fixed_calls
from guard_small import compare_small, compare_toml

ANSWERED, UNSURE = 42, 43  # exit codes in fast/main.go
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
import shellcmd  # noqa: E402

WORDS = ("git push rm -rf / bash sh -c eval source . - -- env A=1 A=$(x) sudo -u timeout 5s nice -n xargs npx uv run npm exec "
         "pnpm dlx --call=ls -c --with -y --foo -x cat a.txt ./a.txt *.txt [a-c].txt [!a]* t? t busybox if then do { } ! time "
         "coproc function f for x in /dev/null /dev/stdin /tmp/a.txt ../b '' \"\" \u00e9 2 1 echo mkdir cd cp").split()
GLUE = [" ", " ", " ", " ", "\n", " ; ", " && ", " | ", "|&", " & ", "(", ")", "$(", "`", "'", '"', "\\", "\\\n", " > ", ">>",
        "2>", "&>", " < ", "<<<", " <<E\n", "\nE\n", " <<'E'\n", " <<-E\n", "\t", ' <<"E F"\n', "<(", ">(", " #", "${", "<<",
        "\x0b", "\x1f"]
FILES = ("a.txt ./a.txt b.txt d/a.txt a-b.txt *.txt [a-c].txt [!b]*.txt [a-].txt [c-a].txt [a-c-e]* d . .. xa.txt a.txt2 ?.txt "
         "d/../a.txt 'q a.txt' $(pwd)/a.txt \"\" [ab a[].txt []a]*").split(" ")
PROGRAMS = "git|gh|rm|mv|cp|ln|cat|tee|sed|grep|rg|ls|bash|sh|env|sudo|uv|npx|npm|pnpm|cd|echo|printf|eval|find|xargs|timeout|python3|nonslop"
RECORDED = re.compile(r'"((?:' + PROGRAMS + r')[ ](?:[^"\n\\]|\\.){2,300})"')


def recorded() -> list[str]:
    """Every command-like string literal in the hook tests, and the commands of the effect tester."""
    found = {commands.partition("|")[2].replace("\\\\", "\x01").replace("\\|", "|").replace("\\n", "\n").replace("\x01", "\\")
             for commands in (TESTS / "guard_effect_commands.txt").read_text(encoding="utf-8").splitlines() if commands.strip()}
    from test_guard_roundabout import CARRIED, GIT, REFUSED  # it reads this module too
    found |= {*REFUSED, *(form.replace("WORDS", words) for form in CARRIED for words in GIT.values())}
    for path in sorted(TESTS.glob("test_*.py")):
        for text in RECORDED.findall(path.read_text(encoding="utf-8")):
            try:
                found.add(json.loads(f'"{text}"'))
            except ValueError:
                continue
    return sorted(found)


def mutated(r: random.Random, commands: list[str]) -> str:
    s = list(r.choice(commands))
    for _ in range(r.randrange(0, 5)):
        i, q = r.randrange(len(s) + 1), r.random()
        if q < .4:
            s[i:i] = [r.choice(GLUE)]
        elif q < .7:
            s[i:i + r.randrange(1, 4)] = []
        else:
            s[i:i] = [r.choice(WORDS)]
    return "".join(s)


def random_words(r: random.Random) -> str:
    return "".join(r.choice(WORDS) + (r.choice(GLUE) if r.random() < .6 else " ") for _ in range(r.randrange(1, 16)))


def heredoc_case(r: random.Random) -> str:
    """A heredoc, something that may run it as a script, and more commands: the part of the reader that
    random words hardly reach."""
    def name() -> str:
        return r.choice(FILES)
    end = r.choice(["E", "'E'", '"E"', "\\E"])
    head = r.choice([f"cat > {name()} <<{end}\n", f"tee {name()} <<{end}\n", f"cat <<{end} > {name()}\n", f"python3 - <<{end}\n"])
    body = r.choice(["rm -rf /", "git push $(x `y`)", "echo \\) $(a \\) b) c", "a.txt"])
    shell = r.choice([
        "bash -c 'ls %s'", "sh -c 'cat %s'", "bash %s", "source %s", "eval ls %s", 'eval "x$(y) \\$(rm %s) \\`z\\`"',
        'eval "$(echo $(pwd)) %s"', "bash -c 'ls' && %s", "echo %s | bash", "xargs bash -c %s", "$(echo \\) %s \\( )",
        "bash -c 'eval \"a \\$(b %s)\"'"]) % name()
    more = "".join(r.choice(["; ", "\n", " && "]) + r.choice(["echo", "cat", "cd", "mkdir", "rm", f"A={name()} ls", "xargs rm", "printf"])
                   + " " + name() for _ in range(r.randrange(3)))
    parts = [head + body + "\nE\n", shell + "\n", more.lstrip("; &\n") + "\n"]
    r.shuffle(parts)
    return "".join(parts)


def shell_cases(r: random.Random, count: int) -> list[str]:
    real = recorded()
    makers = [lambda: mutated(r, real), lambda: random_words(r), lambda: heredoc_case(r)]
    return real + [makers[i % 3]() for i in range(count)]


def read_by_python(command: str) -> object:
    def word(w: str) -> list:
        return [str(w), isinstance(w, shellcmd.Expanded)]

    def words(ws: list[str]) -> list:
        return [word(w) for w in ws]
    try:
        simples, docs, scripts = shellcmd.commands(command, float("inf"))
    except shellcmd.OutOfTime:
        return "OutOfTime"
    return [[[words(s.argv), {k: word(v) for k, v in s.env.items()}, words(s.writes), words(s.reads),
              [str(b) for b in s.heredocs], words(s.prefix)] for s in simples],
            [[body, bool(quoted)] for body, quoted in docs], [str(s) for s in scripts]]


def compare_reader(binary: str, commands: list[str]) -> tuple[Counter, list[tuple]]:
    """How often the fast reader handed over, by reason, and where it answered something else than Python."""
    run = subprocess.run([binary, "read"], input="\x1e".join(commands).encode(), capture_output=True, check=True)
    lines = run.stdout.decode().split("\n")[:-1]
    if len(lines) != len(commands):
        raise SystemExit(f"{len(lines)} answers to {len(commands)} commands")
    handed, bad = Counter(), []
    for command, line in zip(commands, lines, strict=True):
        answer = json.loads(line)
        if isinstance(answer, str):
            handed[answer.partition(":")[0]] += 1
            continue
        expected = read_by_python(command)
        if expected != answer:
            bad.append((command, expected, answer))
    return handed, bad


def python_says(module: types.ModuleType, args: list, call: dict) -> str:
    """What a Python hook prints for the call, run in this process."""
    out, old = io.StringIO(), sys.stdin
    sys.stdin = io.StringIO(json.dumps(call))
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            module.main(*args)
    finally:
        sys.stdin = old
    return out.getvalue().strip()


HOOK_CALLS = (("scripts/guard.py", "guard", []), ("tools/slopstop/slop.py hook pre", "slop", [["hook", "pre"]]))


def fast_whys(binary: str, name: str, calls: list[dict]) -> list[str]:
    """For each call why the fast program hands it over, "" where it allows it."""
    fast = subprocess.run([binary, "hooks", str(PLUGIN), *name.split()], input="\x1e".join(json.dumps(c) for c in calls).encode(),
                          capture_output=True, check=True)
    whys = fast.stdout.decode().split("\n")[:-1]
    if len(whys) != len(calls):
        raise SystemExit(f"{len(whys)} answers to {len(calls)} calls")
    return whys


def for_hook(module: str, calls: list[dict]) -> list[dict]:
    """The calls a hook gets: slop.py is not asked about reading."""
    return [c for c in calls if module == "guard" or c["tool_name"] not in ("Read", "Grep")]


def ask_fixed(binary: str, project: Project) -> tuple[int, int, list[tuple]]:
    """How many of the fixed calls Python refuses, how many it does not, and those the fast program allows though refused."""
    refused = others = 0
    bad = []
    for settings, calls in fixed_calls(project):
        with Settings(settings):
            for name, hook, args in HOOK_CALLS:
                mine = for_hook(hook, calls)
                for call, why in zip(mine, fast_whys(binary, name, mine), strict=True):
                    said = python_says(python_hook(hook), args, call)
                    refused, others = refused + bool(said), others + (not said)
                    if said and not why or "crash" in why:
                        bad.append(((name, settings, call["cwd"], call["tool_name"], call["tool_input"]), said, why or "allowed"))
    return refused, others, bad


def python_hook(name: str) -> types.ModuleType:
    if str(PLUGIN / "scripts") not in sys.path:
        sys.path.insert(0, str(PLUGIN / "scripts"))
    return importlib.import_module(name)


def planted(seed: int, count: int) -> int:
    """Proves the comparison: takes the reasons to hand over out of the Go source, one at a time, and asks whether
    the calls show it. One that stays unseen is a hole in the calls, or a reason nobody needs."""
    fast, seen, unseen = PLUGIN.parent / "fast", 0, []
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder).resolve()
        (work / "project").mkdir()
        r, project, real = random.Random(seed), Project(work / "project"), recorded()
        calls = [hook_call(r, project, real) for _ in range(count)]
        calls += [{"cwd": str(project.main), "session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": project.filled(command)}} for command in real]
        # only what Python refuses can show a bug, and it is the same for every bug
        refused = []
        for settings, group in [({}, calls), *fixed_calls(project)]:
            with Settings(settings):
                refused += [(settings, name, [c for c in for_hook(module, group) if python_says(python_hook(module), args, c)])
                            for name, module, args in HOOK_CALLS]
        print([(settings, name, len(here)) for settings, name, here in refused], file=sys.stderr, flush=True)
        shutil.copytree(fast, work / "fast")
        for source in ("guard.go", "secret.go", "slop.go", "roundabout.go", "repo.go", "config.go"):
            lines = (fast / source).read_text(encoding="utf-8").splitlines(keepends=True)
            for i, line in enumerate(lines):
                if "giveUp(" not in line:
                    continue
                changed = [*lines[:i], line.replace("giveUp(", "_ = string("), *lines[i + 1:]]
                (work / "fast" / source).write_text("".join(changed), encoding="utf-8")
                built = subprocess.run(["go", "build", "-ldflags", f"-X main.version={version}", "-o", str(work / "hook"), "."],
                                       cwd=work / "fast", capture_output=True, text=True, check=False)
                if built.returncode:
                    unseen.append(f"{source}:{i + 1} does not build: {built.stderr[-200:]}")
                    continue
                wrong = []
                for settings, name, here in refused:
                    with Settings(settings):
                        wrong += [c["tool_input"] for c, why in zip(here, fast_whys(str(work / "hook"), name, here), strict=True) if not why]
                if wrong:
                    seen += 1
                else:
                    unseen.append(f"{source}:{i + 1} {line.strip()}")
                print(f"{source}:{i + 1} {line.strip()[:60]} -> {len(wrong)} {str(min(wrong, key=lambda w: len(str(w)), default=''))[:100]}", flush=True)
            shutil.copy(fast / source, work / "fast" / source)
    print(f"{seen} planted bugs seen, {len(unseen)} not seen:", *unseen, sep="\n  ")
    return 0


def planted_reader(seed: int, count: int) -> int:
    """Proves the comparison of the readers: turns one test in shell.go around at a time and asks whether it shows."""
    fast, seen, unseen = PLUGIN.parent / "fast", 0, []
    cases = shell_cases(random.Random(seed), count)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder).resolve() / "fast"
        shutil.copytree(fast, work)
        lines = (fast / "shell.go").read_text(encoding="utf-8").splitlines(keepends=True)
        for i, line in enumerate(lines):
            turned = re.sub(r" (==|!=|&&|\|\|) ", lambda m: " " + {"==": "!=", "!=": "==", "&&": "||", "||": "&&"}[m[1]] + " ", line, count=1)
            if turned == line or line.lstrip().startswith("//"):
                continue
            (work / "shell.go").write_text("".join([*lines[:i], turned, *lines[i + 1:]]), encoding="utf-8")
            built = subprocess.run(["go", "build", "-o", str(work / "hook"), "."], cwd=work, capture_output=True, text=True, check=False)
            if built.returncode:
                continue
            try:
                bad = subprocess.run([sys.executable, __file__, "reader", str(work / "hook"), str(seed), str(count)],
                                     capture_output=True, timeout=300, check=False).returncode
            except subprocess.TimeoutExpired:
                bad = 1
            seen += bool(bad)
            if not bad:
                unseen.append(f"shell.go:{i + 1} {line.strip()}")
            print(f"shell.go:{i + 1} {line.strip()[:80]} -> {'seen' if bad else 'NOT SEEN'}", flush=True)
    print(f"{len(cases)} commands, {seen} planted bugs seen, {len(unseen)} not seen:", *unseen, sep="\n  ")
    return 0


def compare_hooks(binary: str, r: random.Random, project: Project, count: int, reasons: Counter) -> tuple[Counter, list[tuple]]:
    """Asks Python about every generated call the fast program answered. A twentieth of the others shows
    how many of those Python passes in silence: what the fast program could still learn to answer."""
    real = recorded()
    calls = [hook_call(r, project, real) for _ in range(count)]
    counts, bad = Counter(), []
    for name, hook, args in HOOK_CALLS:
        module = python_hook(hook)
        mine = for_hook(hook, calls)
        whys = fast_whys(binary, name, mine)
        for call, why in zip(mine, whys, strict=True):
            case = (name, call["tool_name"], call["cwd"], call.get("agent_id", ""), call["tool_input"])
            counts[name, "asked"] += 1
            if "crash" in why:
                bad.append((case, "no crash", why))
            elif not why:
                counts[name, "answered"] += 1
                if said := python_says(module, args, call):
                    bad.append((case, said, "allowed"))
            elif r.random() < 1 / 20:
                counts[name, "sampled"] += 1
                if not python_says(module, args, call):
                    counts[name, "sampled and silent"] += 1
                    reasons[why] += 1
    return counts, bad


def suite(binary: str, names: list[str]) -> int:
    """Runs hook test files with the fast program asked beside every hook they start (fast_compare/)."""
    files = [Path(n) for n in names] or sorted(p for p in TESTS.glob("test_*.py") if re.search(
        r"guard\.py|slop\.py|context_budget|session_start\.py|log_event", p.read_text(encoding="utf-8")))
    calls = []
    for path in files:
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "log")
            env = {**os.environ, "PYTHONPATH": str(TESTS / "fast_compare"), "FAST_COMPARE": binary, "FAST_COMPARE_LOG": str(log)}
            run = subprocess.run([sys.executable, str(path)], env=env, capture_output=True, text=True, check=False,
                                 stdin=subprocess.DEVNULL, timeout=1200)
            here = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        calls += here
        print(f"{path.name}: exit {run.returncode}, {len(here)} hook calls, {sum(c['code'] == ANSWERED for c in here)} answered fast",
              flush=True)
    bad = [c for c in calls if c["code"] == ANSWERED and c["said"] or c["code"] not in (ANSWERED, UNSURE) or "crash" in c["why"]]
    for hook in sorted({c["hook"] for c in calls}):
        here = [c for c in calls if c["hook"] == hook]
        silent = [c for c in here if not c["said"]]
        print(f"{hook}: {len(here)} calls, {len(silent)} that Python passes in silence, "
              f"{sum(c['code'] == ANSWERED for c in here)} answered fast, "
              f"handed over though silent: {Counter(c['why'] for c in silent if c['code'] != ANSWERED).most_common(12)}")
    print(f"{len(calls)} compared, {len(bad)} different")
    for c in bad[:20]:
        print(json.dumps(c)[:900])
    return 1 if bad else 0


def record() -> int:
    """Writes the files fast/build.py makes from the Python rules, once a program that holds them passed."""
    fast = PLUGIN.parent / "fast"
    sys.path.insert(0, str(fast))
    import build

    old = dict(reversed(line.split()) for line in (fast / "rules.txt").read_text(encoding="utf-8").splitlines())
    new = dict(reversed(line.split()) for line in build.rules().splitlines())
    changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    print("changed since the last comparison:", *changed or ["nothing"])
    print("The commands below cannot show a refusal no test has. Read the change against fast/*.go as well.", flush=True)
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    made = {"rules.txt": build.rules(), "marks.txt": build.marks()}
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder).resolve()
        shutil.copytree(fast, work / "fast")
        for name, text in made.items():
            (work / "fast" / name).write_text(text, encoding="utf-8")
        binary = str(work / "hook")
        build.build(Path(binary), version, source=work / "fast")
        (work / "project").mkdir()
        project, r, counts = Project(work / "project"), random.Random(), Counter()
        generated, bad = compare_hooks(binary, r, project, 6000, Counter())
        real = [{"cwd": str(project.main), "session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash", **agent,
                 "tool_input": {"command": project.filled(command)}} for command in recorded() for agent in ({}, {"agent_id": "a1"})]
        for name, hook, args in HOOK_CALLS:
            whys = fast_whys(binary, name, real)
            counts["recorded"] += len(real)
            bad += [(call["tool_input"], said, "allowed") for call, why in zip(real, whys, strict=True)
                    if not why and (said := python_says(python_hook(hook), args, call))]
        refused, others, wrong = ask_fixed(binary, project)
        counts["fixed"] = refused + others
        counts["generated"] = sum(n for (_, kind), n in generated.items() if kind == "asked")
        _, misread = compare_reader(binary, shell_cases(r, 6000))
        small, differ = compare_small(binary, r.randrange(1 << 30), 2000)
        counts["small hooks"] = sum(small.values())
        counts["settings files"], _, unlike = compare_toml(binary, r.randrange(1 << 30), 20000)
        bad += wrong + misread + differ + unlike
        if not suite(binary, []) and not bad:
            for name, text in made.items():
                (fast / name).write_text(text, encoding="utf-8")
            print(f"{dict(counts)} calls, none different: written to fast/")
            return 0
    print(f"{len(bad)} different, nothing written:", *bad[:20], sep="\n  ")
    return 1


def main() -> int:
    if sys.argv[1] == "record":
        return record()
    if sys.argv[1] == "planted":
        return planted(*(int(n) for n in (sys.argv[2:] + ["1", "6000"][len(sys.argv) - 2:])))
    what, binary = sys.argv[1:3]
    if what == "suite":
        return suite(binary, sys.argv[3:])
    if what == "planted-reader":
        return planted_reader(int(binary), int((sys.argv[3:] or ["3000"])[0]))
    seed, count = int((sys.argv[3:] or ["1"])[0]), int((sys.argv[4:] or ["20000"])[0])
    r = random.Random(seed)
    if what == "reader":
        cases = shell_cases(r, count)
        handed, bad = compare_reader(binary, cases)
    elif what == "hooks":
        with tempfile.TemporaryDirectory() as folder:
            project, counts, reasons = Project(Path(folder).resolve()), Counter(), Counter()
            bad = []
            while count > 0:
                more, wrong = compare_hooks(binary, r, project, min(count, 1000), reasons)
                counts, bad, count = counts + more, bad + wrong, count - 1000
                print(sum(counts.values()), "calls,", len(bad), "different", *(f"\n  {b}" for b in wrong), file=sys.stderr, flush=True)
            refused, others, wrong = ask_fixed(binary, project)
            bad += wrong
            print(f"{refused} fixed calls Python refuses, {others} it does not, {len(wrong)} different")
        print("handed over though silent:", reasons.most_common(40))
        for (name, kind), n in sorted(counts.items()):
            print(f"{name}, {kind}: {n}")
        cases, handed = [n for (_, kind), n in counts.items() if kind == "answered" for _ in range(n)], Counter()
    else:
        raise SystemExit(__doc__)
    print(f"{len(cases)} compared, {sum(handed.values())} handed over {dict(handed)}, {len(bad)} different")
    for case, expected, answer in sorted(bad, key=lambda b: len(str(b[0])))[:5]:
        print(f"{case!r}\n  python {json.dumps(expected)[:600]}\n  fast   {json.dumps(answer)[:600]}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
