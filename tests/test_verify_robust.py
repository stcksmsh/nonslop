"""The gates share one deadline, the gate cache keys on expect and timeout, concurrent verifies of one
head keep their own trees and gate logs, leftover verify trees of a reused pid are removed, a hung slop
check fails verify (with or without gate files), a crashed slop-stop lets the agent stop with one line and
still notes its hand-back, as not passed, and a stopped gate cleans up and leaves no process behind.
[verify].setup prepares the fresh worktree, and the `ok` line says what a pass did not prove.
Run: python3 tests/test_verify_robust.py"""
import contextlib
import importlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
gates = importlib.import_module("gates")
nonslop_config = importlib.import_module("nonslop_config")
slop_stop = importlib.import_module("slop_stop")

BIN = PLUGIN / "cli" / "nonslop"
PY = sys.executable
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{str(detail)[:1500]}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def script(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def shared_deadline(work: Path) -> None:
    # Gate a passes while Python starts in under 2 s (6 - 4), and b is cut only if the two share the 6 s.
    sleep = script(work / "sleep.py", "import time; time.sleep(4)\n")
    config = {"commands": {"a": f"{PY} {sleep}", "b": f"{PY} {sleep}"}, "done": {"run": ["a", "b"]}}
    logs = work / "deadline-logs"
    logs.mkdir()
    with mock.patch.object(gates, "DEADLINE_S", 6):
        start = time.monotonic()
        failures = gates.run_gates(config, work, logs)
        took = time.monotonic() - start
    check("the second of two gates is cut off at the shared deadline, naming it and the deadline",
          len(failures) == 1 and "gate 'b'" in failures[0] and "shared deadline of 6 s" in failures[0], failures)
    check("two gates past half the deadline stay within the deadline", took < 7.5, took)


def cache_key(work: Path) -> None:
    repo = work / "cache"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "f").write_text("x\n", encoding="utf-8")
    git(repo, "add", "f")
    git(repo, "commit", "-qm", "x")
    count = work / "count"
    counter = script(work / "count.py", f"open({str(count)!r}, 'a').write('x'); print('3 passed')\n")
    logs = work / "cache-logs"
    logs.mkdir()

    def runs(timeout: int, expect: str | None) -> int:
        assert gates.run_gate("t", f"{PY} {counter}", repo, logs, timeout, expect) is None
        return len(count.read_text()) if count.exists() else 0

    check("the same gate on the same commit runs once", runs(60, None) == 1 and runs(60, None) == 1)
    check("a changed expect pattern misses the cache", runs(60, r"\d+ passed") == 2)
    check("a changed timeout misses the cache", runs(61, r"\d+ passed") == 3)


def make_repo(work: Path, name: str, config: str) -> Path:
    origin = work / f"{name}.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = work / name
    git(work, "clone", "-q", str(origin), str(repo))
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def app():\n    return 1\n", encoding="utf-8")
    (repo / ".nonslop.toml").write_text(config + "\n[commits]\ncheck = false\n", encoding="utf-8")
    git(repo, "add", ".gitignore", "src/app.py", ".nonslop.toml")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo


# Like OPEN_GATE in tests/test_verify_trust.py (the machine gate passes), plus `patch`, run before the CLI.
def nonslop(repo: Path, patch: str, *args: str, background: bool = False):
    code = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import gate, slices, slice_cli; "
            f"gate.evaluate = lambda path: 0; {patch}; sys.argv = sys.argv[2:]; "
            "runpy.run_path(sys.argv[0], run_name='__main__')")
    command = [PY, "-c", code, str(PLUGIN / "scripts"), str(BIN), *args]
    if background:
        return subprocess.Popen(command, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return subprocess.run(command, cwd=repo, capture_output=True, text=True, timeout=300, check=False)


def slice_branch(repo: Path, slug: str, extra: str = "") -> str:
    brief = repo / ".claude" / "briefs" / f"{slug}.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: src/\n\n{extra}"
                     f"## Done means\n1. src/app.py returns 2 when called\n", encoding="utf-8")
    result = nonslop(repo, "pass", "slice", "new", str(brief), "--force")
    assert result.returncode == 0, result.stdout + result.stderr
    tree = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"claude/{slug}", str(tree), "origin/main")
    (tree / "src" / "app.py").write_text("def app():\n    return 2\n", encoding="utf-8")
    git(tree, "add", "src/app.py")
    git(tree, "commit", "-qm", slug)
    git(tree, "push", "-q", "-u", "origin", f"claude/{slug}")
    return git(tree, "rev-parse", "HEAD")


def concurrent_verifies(work: Path) -> None:
    seen = work / "seen"
    gate_script = script(work / "where.py", f"import os, time; open({str(seen)!r}, 'a').write(os.getcwd() + '\\n'); "
                                            "time.sleep(8)\n")
    repo = make_repo(work, "twice", f"[slice]\nmax_in_flight = 9\n[commands]\nwhere = '{PY} {gate_script}'\n"
                                    "[verify]\nrun = ['where']\n")
    head = slice_branch(repo, "twice")
    first = nonslop(repo, "pass", "slice", "verify", "claude/twice", background=True)
    time.sleep(1)
    second = nonslop(repo, "pass", "slice", "verify", "claude/twice", background=True)
    outs = [proc.communicate(timeout=300)[0] for proc in (first, second)]
    trees = [Path(line).name for line in seen.read_text().splitlines()] if seen.exists() else []
    check("two verifies of one head at once both pass", first.returncode == 0 and second.returncode == 0, outs)
    check("two verifies of one head at once run in trees of their own, named by pid",
          sorted(trees) == sorted(f"{head[:12]}-{proc.pid}" for proc in (first, second)), (trees, outs))


def concurrent_gate_logs(work: Path) -> None:
    gate_script = script(work / "fail.py", "import os, sys, time; print('ran in', os.path.basename(os.getcwd()), "
                                           "flush=True); time.sleep(6); sys.exit(1)\n")
    repo = make_repo(work, "logs", f"[slice]\nmax_in_flight = 9\n[commands]\nfail = '{PY} {gate_script}'\n"
                                   "[verify]\nrun = ['fail']\n")
    head = slice_branch(repo, "logs")
    first = nonslop(repo, "pass", "slice", "verify", "claude/logs", background=True)
    time.sleep(2)
    second = nonslop(repo, "pass", "slice", "verify", "claude/logs", background=True)
    outs = [proc.communicate(timeout=300)[0] for proc in (first, second)]
    logs = [next((line.split("full log: ", 1)[1].strip() for line in out.splitlines() if "full log: " in line), "")
            for out in outs]
    own = [f"{head[:12]}-{proc.pid}" for proc in (first, second)]
    check("two concurrent verifies of one head write their gate output to different log files",
          all(logs) and logs[0] != logs[1], (logs, outs))
    check("each concurrent verify's failure shows and names a log holding its own run's output",
          all(f"ran in {name}" in out and Path(log).is_file() and f"ran in {name}" in Path(log).read_text()
              for name, out, log in zip(own, outs, logs, strict=True)),(own, logs, outs))


def hung_slop(work: Path) -> None:
    hang = script(work / "hang.py", "import time; time.sleep(120)\n")
    repo = make_repo(work, "hung", f"[slice]\nmax_in_flight = 9\n[commands]\nok = '{PY} -c pass'\n[verify]\nrun = ['ok']\n")
    slice_branch(repo, "hung")
    slice_branch(repo, "hunggates", "## Gate files\n- `.nonslop.toml`\n\n")
    patch = f"import pathlib; slices.SLOP = pathlib.Path({str(hang)!r}); slices.SLOP_TIMEOUT_S = 2"
    for branch, how in (("claude/hung", ""), ("claude/hunggates", " with gate files on the record")):
        start = time.monotonic()
        result = nonslop(repo, patch, "slice", "verify", branch)
        took = time.monotonic() - start
        check(f"a hung slop check{how} fails verify with the timeout line instead of hanging",
              result.returncode == 1 and "FAIL slop checks: timed out after 2 s" in result.stdout and took < 60,
              (result.returncode, took, result.stdout, result.stderr))


def leftover_trees(work: Path) -> None:
    repo = make_repo(work, "leftover", f"[slice]\nmax_in_flight = 9\n[commands]\nok = '{PY} -c pass'\n"
                                       "[verify]\nrun = ['ok']\n")
    head = slice_branch(repo, "leftover")
    verify_dir = nonslop_config.state_dir(nonslop_config.load_config(repo)[0], repo) / "verify"
    # Made inside the verify process, so the leftover carries its own pid, as after a SIGKILL and pid reuse.
    ours = (f"import os, subprocess; subprocess.run(['git', 'worktree', 'add', '-q', '--detach', "
            f"{str(verify_dir)!r} + '/{head[:12]}-' + str(os.getpid()), {head!r}], check=True)")
    result = nonslop(repo, ours, "slice", "verify", "claude/leftover")
    check("a leftover verify tree named by our own pid is removed and verify passes",
          result.returncode == 0 and not list(verify_dir.glob(f"{head[:12]}-*")), (result.stdout, result.stderr))
    dead = subprocess.Popen([PY, "-c", "pass"])
    dead.wait()
    other = verify_dir / f"{'0' * 12}-{dead.pid}"
    git(repo, "worktree", "add", "-q", "--detach", str(other), head)
    result = nonslop(repo, "pass", "slice", "verify", "claude/leftover")
    check("a leftover verify tree of another head is removed too", result.returncode == 0 and not other.exists(),
          (result.stdout, result.stderr))
    sleeper = subprocess.Popen([PY, "-c", "import time; time.sleep(300)"])
    tree = verify_dir / f"{'1' * 12}-{sleeper.pid}"
    try:
        for age, kept, how in ((3 * 3600, False, "older than any verify is removed"), (0, True, "is kept")):
            if not tree.exists():
                git(repo, "worktree", "add", "-q", "--detach", str(tree), head)
            then = time.time() - age
            os.utime(tree, (then, then))
            result = nonslop(repo, "pass", "slice", "verify", "claude/leftover")
            check(f"a leftover verify tree of a live foreign pid {how}, and verify passes",
                  result.returncode == 0 and tree.exists() == kept, (tree.exists(), result.stdout, result.stderr))
    finally:
        sleeper.kill()
        sleeper.wait()
        if tree.exists():
            git(repo, "worktree", "remove", "--force", str(tree))


def old_gate_logs(work: Path) -> None:
    repo = make_repo(work, "prune", f"[slice]\nmax_in_flight = 9\n[commands]\nok = '{PY} -c pass'\n"
                                    "[verify]\nrun = ['ok']\n")
    slice_branch(repo, "prune")
    verify_dir = nonslop_config.state_dir(nonslop_config.load_config(repo)[0], repo) / "verify"
    verify_dir.mkdir(parents=True, exist_ok=True)
    stale, fresh, named = (verify_dir / name for name in ("gate-ok-0123456789ab-111.log",
                                                         "gate-ok-0123456789ab-222.log", "gate-ok.log"))
    then = time.time() - 8 * 24 * 3600
    for log in (stale, fresh, named):
        log.write_text("x\n", encoding="utf-8")
    for log in (stale, named):
        os.utime(log, (then, then))
    result = nonslop(repo, "pass", "slice", "verify", "claude/prune")
    check("verify removes a gate run log older than 7 days and keeps a fresh one and a gate-<name>.log",
          result.returncode == 0 and not stale.exists() and fresh.exists() and named.exists(),
          (stale.exists(), fresh.exists(), named.exists(), result.stdout, result.stderr))


def crashed_slop_stop(work: Path) -> None:
    repo = work / "crash"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".nonslop.toml").write_text("[done]\nrun = []\n", encoding="utf-8")
    hook_input = {"hook_event_name": "PreToolUse", "tool_name": "SubagentHandback", "agent_type": nonslop_config.BUILDER,
                  "agent_id": "a1", "tool_use_id": "toolu_1", "cwd": str(repo), "session_id": "s",
                  "tool_input": {"message": "DONE"}}

    def crash(*_args: object) -> int:
        raise KeyError("branch")

    real_check, real_stdin = slop_stop.check, sys.stdin
    slop_stop.check, sys.stdin = crash, io.StringIO(json.dumps(hook_input))
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = slop_stop.main()
    except KeyError:
        code = 1
    finally:
        slop_stop.check, sys.stdin = real_check, real_stdin
    config = nonslop_config.load_config(repo)[0]
    note = nonslop_config.read_json(nonslop_config._handback_file(config, repo, "slop-stop", "a1"))
    check("slop-stop crashing before its note lets the agent go and still notes the hand-back",
          code == 0 and note.get("last", {}).get("call") == "toolu_1", (code, note))
    said = out.getvalue().splitlines()
    check("a crashed slop-stop says in one line that the check did not run, naming the error",
          len(said) == 1 and "slop check did not run: KeyError" in json.loads(said[0])["systemMessage"]
          and "Traceback" not in err.getvalue(), (out.getvalue(), err.getvalue()))
    check("the SubagentStop after a crashed slop-stop does not read the hand-back as checked",
          not nonslop_config.handback_checked(config, repo, "slop-stop", "a1", "toolu_1"), note)


def no_git(work: Path) -> None:
    repo = work / "nogit"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".nonslop.toml").write_text("[done]\nrun = []\n", encoding="utf-8")
    hook_input = {"hook_event_name": "Stop", "cwd": str(repo), "session_id": "s", "last_assistant_message": "done"}
    result = subprocess.run([PY, str(PLUGIN / "scripts" / "slop_stop.py")], input=json.dumps(hook_input),
                            capture_output=True, text=True, check=False, env={**os.environ, "PATH": str(work / "none")})
    check("with no git, slop-stop lets the session stop with one line that the check did not run",
          result.returncode == 0 and len(result.stdout.splitlines()) == 1 and "did not run" in result.stdout
          and "Traceback" not in result.stderr, (result.returncode, result.stdout, result.stderr))


def running(pid: int) -> bool:
    """Whether `pid` still runs. A killed orphan stays a zombie until init reaps it."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def gone(pid_file: Path) -> bool:
    """Whether the process that wrote `pid_file` ends within a few seconds; it is killed if not."""
    pid = int(pid_file.read_text())
    until = time.monotonic() + 5
    while running(pid) and time.monotonic() < until:
        time.sleep(0.05)
    if running(pid):
        os.kill(pid, signal.SIGKILL)
        return False
    return True


def appears(path: Path) -> None:
    until = time.monotonic() + 30
    while not (path.exists() and path.read_text()) and time.monotonic() < until:
        time.sleep(0.05)


def start_gates(folder: Path) -> subprocess.Popen:
    """`nonslop gates` in a process group of its own, which prints its stack when `ctrl_c` finds it hung."""
    return subprocess.Popen([PY, "-X", "faulthandler", str(BIN), "gates"], cwd=folder, start_new_session=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def ctrl_c(proc: subprocess.Popen, number: int = signal.SIGINT) -> tuple[bool, str, str]:
    """Signals the group as a terminal's Ctrl-C does and waits. Returns whether the process was still there
    30 s later, with its output: a hang fails its check, with the stack, instead of ending the whole file."""
    os.killpg(proc.pid, number)
    try:
        return False, *proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.send_signal(signal.SIGABRT)
        return True, *proc.communicate(timeout=30)


def stopped_gates(work: Path) -> None:
    if not Path("/proc/self/stat").exists():
        print("skip the stopped-gate cases: no /proc")
        return
    folder = work / "tree"
    folder.mkdir()
    worker = script(folder / "worker.py", "import os, pathlib, signal, sys, time\n"
                    "if sys.argv[2:] == ['stubborn']:\n    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                    "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(60)\n")
    gate_script = script(folder / "gate.py", "import subprocess, sys\n"
                         f"subprocess.run([sys.executable, {str(worker)!r}, *sys.argv[1:]])\n")

    failure = gates.run_gate("t", f"{PY} {gate_script} limit.pid", folder, folder, 3)
    check("a gate stopped at its time limit leaves no child running",
          "timed out" in (failure or "") and gone(folder / "limit.pid"), failure)

    # a wrapped gate is stopped with SIGTERM first; one that ignores it is killed with its children
    proc = subprocess.Popen([PY, str(gate_script), "stubborn.pid", "stubborn"], cwd=folder, start_new_session=True)
    appears(folder / "stubborn.pid")
    real, gates.STOP_GRACE_S = gates.STOP_GRACE_S, 1
    try:
        gates.stop_gate(proc, True)
    finally:
        gates.STOP_GRACE_S = real
    check("a wrapped gate's child that ignores SIGTERM is killed", gone(folder / "stubborn.pid"))

    for name, number in (("ctrlc", signal.SIGINT), ("term", signal.SIGTERM)):
        (folder / ".nonslop.toml").write_text(f"[commands]\nslow = '{PY} {gate_script} {name}.pid'\n"
                                              "[done]\nrun = ['slow']\n", encoding="utf-8")
        proc = start_gates(folder)
        appears(folder / f"{name}.pid")
        hung, out, err = ctrl_c(proc, number)  # the gate is not in this group
        stopped = gone(folder / f"{name}.pid")
        check(f"{number.name} on `nonslop gates` still stops the gate and its children",
              not hung and proc.returncode != 0 and stopped, (hung, proc.returncode, err, out))


def setup_step(work: Path) -> None:
    ran = work / "installs"
    install = script(work / "install.py", "import pathlib\npathlib.Path('dep').mkdir()\n"
                     f"open({str(ran)!r}, 'a').write('x')\n")
    need = script(work / "need.py", "import pathlib, sys\nsys.exit(not pathlib.Path('dep').is_dir())\n")
    base = f"[slice]\nmax_in_flight = 9\n[commands]\ninstall = '{PY} {install}'\nneed = '{PY} {need}'\n"
    repos = {}
    for name, extra in (("bare", ""), ("prepared", "setup = ['install']\n")):
        repos[name] = make_repo(work, name, base + "[verify]\nrun = ['need']\n" + extra)
        # dep/ is ignored, as node_modules and .venv are: the gate needs what no fresh checkout holds
        (repos[name] / ".gitignore").write_text(".claude/\ndep/\n", encoding="utf-8")
        git(repos[name], "commit", "-qm", "ignore", ".gitignore")
        git(repos[name], "push", "-q")
        slice_branch(repos[name], name)
    result = nonslop(repos["bare"], "pass", "slice", "verify", "claude/bare")
    check("without [verify].setup, a gate that needs an ignored file fails verify",
          result.returncode == 1 and "gate 'need' failed" in result.stdout, result.stdout)
    for _ in range(2):
        result = nonslop(repos["prepared"], "pass", "slice", "verify", "claude/prepared")
    check("[verify].setup runs before the gates, again on a commit it already passed on, and verify passes",
          result.returncode == 0 and ran.read_text() == "xx", (result.stdout, result.stderr))
    state = nonslop_config.state_dir(nonslop_config.load_config(repos["prepared"])[0], repos["prepared"])
    check("the verify worktree is removed with what setup left in it",
          not [path for path in (state / "verify").iterdir() if path.is_dir()], list((state / "verify").iterdir()))


def failing_setup(work: Path) -> None:
    gate_ran = work / "gate-ran"
    boom = script(work / "boom.py", "import sys\nprint('no network')\nsys.exit(7)\n")
    mark = script(work / "mark.py", f"open({str(gate_ran)!r}, 'w').close()\n")
    repo = make_repo(work, "boom", f"[slice]\nmax_in_flight = 9\n[commands]\nfetch = '{PY} {boom}'\n"
                                   f"mark = '{PY} {mark}'\n[verify]\nsetup = ['fetch', 'mark']\nrun = ['mark']\n")
    slice_branch(repo, "boom")
    result = nonslop(repo, "pass", "slice", "verify", "claude/boom")
    check("a failing setup command fails verify under its own name, with its log, and nothing after it runs",
          result.returncode == 1 and "FAIL setup 'fetch' failed (exit 7)" in result.stdout
          and "no network" in result.stdout and "full log: " in result.stdout and "gate '" not in result.stdout
          and not gate_ran.exists(), (result.stdout, result.stderr))
    for name, setup, error in (("unknown", "['nope']", "setup 'nope' is listed in [verify].setup but [commands].nope"),
                               ("typed", "'fetch'", "[verify].setup must be a list of command names")):
        repo = make_repo(work, name, f"[commands]\nfetch = '{PY} -c pass'\n[verify]\nsetup = {setup}\n")
        slice_branch(repo, name)
        result = nonslop(repo, "pass", "slice", "verify", f"claude/{name}")
        check(f"a [verify].setup with an {name} value fails verify naming the key",
              result.returncode == 1 and error in result.stdout, (result.stdout, result.stderr))


def verdict_caveats(work: Path) -> None:
    repo = make_repo(work, "nogates", "[slice]\nmax_in_flight = 9\n")
    head = slice_branch(repo, "nogates")
    real = os.environ.get("SLOP_ONLY_TOOLS")
    os.environ["SLOP_ONLY_TOOLS"] = "git"  # every other tool reads as missing, whatever this machine has
    try:
        result = nonslop(repo, "pass", "slice", "verify", "claude/nogates")
    finally:
        os.environ.pop("SLOP_ONLY_TOOLS") if real is None else os.environ.update(SLOP_ONLY_TOOLS=real)
    lines = result.stdout.splitlines()
    ok = next((line for line in lines if line.startswith("ok ")), "")
    check("a pass without gates says so on the ok line, which keeps its beginning",
          ok.startswith(f"ok  claude/nogates verified at {head[:9]} (slop checks and scope only: no gates configured)"),
          result.stdout)
    check("the ok line names the slop tools the changed Python file needed and did not find",
          ok.endswith("(slop tools missing: ast-grep, basedpyright|pyright, gitleaks, jscpd, ruff, vulture)"), ok)
    check("the JSON verdict line keeps its fields",
          sorted(json.loads(lines[-1])) == ["failures", "ok", "sha", "slice", "type"], lines[-1])
    patch = f"sys.path.append({str(PLUGIN / 'tools' / 'slopstop')!r}); import slop; slop.have = lambda tool: True"
    repo = make_repo(work, "full", f"[commands]\nok = '{PY} -c pass'\n[verify]\nrun = ['ok']\n")
    head = slice_branch(repo, "full")
    result = nonslop(repo, patch, "slice", "verify", "claude/full")
    check("a pass with gates and every tool adds nothing to the ok line",
          f"ok  claude/full verified at {head[:9]}" in result.stdout.splitlines(), result.stdout)


def shallow_clone(work: Path) -> None:
    repo = make_repo(work, "deep", "")
    git(repo, "commit", "-qm", "second", "--allow-empty")
    git(repo, "push", "-q")
    git(repo, "switch", "-qc", "side", "HEAD~1")
    git(repo, "commit", "-qm", "side", "--allow-empty")
    git(repo, "push", "-q", "origin", "side")
    clone = work / "shallow"
    git(work, "clone", "-q", "--depth", "1", "--no-single-branch", (work / "deep.git").as_uri(), str(clone))
    said = nonslop_config.missing_base(clone, "main", "origin/side")
    check("a shallow clone is told to fetch the missing history",
          "`git fetch --unshallow`" in said and "set-head" not in said, said)


def cleanup_on_stop(work: Path) -> None:
    if not Path("/proc/self/stat").exists():
        print("skip the cleanup cases: no /proc")
        return
    folder = work / "clean"
    folder.mkdir()
    catcher = script(folder / "catch.py", "import os, pathlib, signal, sys, time\n"
                     "name = sys.argv[1]\n"
                     "def clean(*_):\n"
                     "    time.sleep(0.5)\n"
                     "    pathlib.Path(name + '.cleaned').touch()\n"
                     "    sys.exit(0)\n"
                     "signal.signal(getattr(signal, name), clean)\n"
                     "pathlib.Path(name + '.pid').write_text(str(os.getpid()))\n"
                     "time.sleep(60)\n")
    for name in ("SIGINT", "SIGTERM"):
        # behind a shell that waits for it, the signal must reach the child, whose cleanup outlasts the shell
        for how, command in (("", f"{PY} {catcher} {name}"),
                             (" behind a shell", f'sh -c "{PY} {catcher} {name}; true"')):
            (folder / f"{name}.pid").unlink(missing_ok=True)
            (folder / f"{name}.cleaned").unlink(missing_ok=True)
            (folder / ".nonslop.toml").write_text(f"[commands]\nslow = '''{command}'''\n[done]\nrun = ['slow']\n",
                                                  encoding="utf-8")
            proc = start_gates(folder)
            appears(folder / f"{name}.pid")
            hung, out, err = ctrl_c(proc)
            cleaned = (folder / f"{name}.cleaned").exists()  # before `gone` waits: cleanup ends before gates does
            stopped = gone(folder / f"{name}.pid")
            check(f"a gate that catches {name}{how} cleans up on Ctrl-C",
                  not hung and cleaned and stopped, (hung, err, out))
    # Linux cuts a process name at 15 bytes, here in the middle of the last character
    named = script(folder / ("x" * 14 + "\u00e9.sh"), "#!/bin/sh\ntrap 'touch named.cleaned; exit 0' TERM\n"
                   "echo $$ > named.pid\nwhile :; do sleep 0.1; done\n")
    named.chmod(0o755)
    proc = subprocess.Popen([str(named)], cwd=folder, start_new_session=True)
    appears(folder / "named.pid")
    gates.stop_gate(proc, False)
    check("a gate whose cut process name is not UTF-8 is asked to end", (folder / "named.cleaned").exists())
    stubborn = script(folder / "stubborn.py", "import os, pathlib, signal, time\n"
                      "signal.signal(signal.SIGINT, signal.SIG_IGN)\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                      "pathlib.Path('stubborn.pid').write_text(str(os.getpid()))\ntime.sleep(60)\n")
    proc = subprocess.Popen([PY, str(stubborn)], cwd=folder, start_new_session=True)
    appears(folder / "stubborn.pid")
    real, gates.CLEAN_GRACE_S = getattr(gates, "CLEAN_GRACE_S", None), 1
    try:
        gates.stop_gate(proc, False)
    finally:
        gates.CLEAN_GRACE_S = real
    check("an unwrapped gate that ignores SIGINT and SIGTERM still ends", gone(folder / "stubborn.pid"))


def body(work: Path) -> None:
    setup_step(work)
    failing_setup(work)
    verdict_caveats(work)
    shallow_clone(work)
    cleanup_on_stop(work)
    stopped_gates(work)
    no_git(work)
    shared_deadline(work)
    cache_key(work)
    crashed_slop_stop(work)
    hung_slop(work)
    leftover_trees(work)
    old_gate_logs(work)
    concurrent_verifies(work)
    concurrent_gate_logs(work)


def totals() -> tuple[int, int]:
    return passed, failed


sys.exit(run("verify-robust-", body, totals))
