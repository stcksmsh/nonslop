"""Checks `nonslop gates`, the CLI's usage and config errors, and tests/run_all.py. Run: python3 tests/test_cli_gates.py [path/to/cli/nonslop]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
BIN = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else PLUGIN / "cli" / "nonslop"
PY = sys.executable


def make_repo(work: Path, name: str, toml: str) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text(toml, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".nonslop.toml", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], cwd=repo, check=True)
    return repo


def gates(repo: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), "gates"], cwd=repo, capture_output=True, text=True, check=False, env=env)


def heavy_gates(work: Path) -> None:
    """A gate that is a heavy build runs through `nonslop heavy`, except on CI; a timeout while it waits says so."""
    proc = work / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text(f"MemTotal: {64 * 1024 ** 2} kB\nMemAvailable: {60 * 1024 ** 2} kB\n", encoding="utf-8")
    state = work / "state"
    env = {key: value for key, value in os.environ.items() if key != "CI"}
    env.update(XDG_CONFIG_HOME=str(work / "config"), XDG_STATE_HOME=str(state), NONSLOP_MACHINE_PROC=str(proc))
    marker, tools = work / "reserved", work / "tools"
    tools.mkdir()
    stub = tools / "gradlew"  # named like a build so the gate is heavy; records the reservations it ran under
    stub.write_text(f"#!{PY}\nimport json, pathlib, sys, time\n"
                    f"jobs = pathlib.Path({str(state / 'nonslop' / 'heavy.json')!r})\n"
                    "running = [j for j in json.loads(jobs.read_text() or '{}').values() if j['running']] "
                    "if jobs.exists() else []\n"
                    f"pathlib.Path({str(marker)!r}).write_text(json.dumps(running))\n"
                    "time.sleep(30 if sys.argv[1:] == ['hang'] else 0)\n", encoding="utf-8")
    stub.chmod(0o755)
    repo = make_repo(work, "heavy", f"[commands]\nbuild = '{stub} test'\n[done]\nrun = ['build']\n")
    result = gates(repo, env)
    reserved = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else None
    assert result.returncode == 0 and reserved and reserved[0]["kind"] == "gradle", (result.stdout, reserved)
    marker.unlink()
    result = gates(repo, {**env, "CI": "1"})
    reserved = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else None
    assert result.returncode == 0 and reserved == [], ("with CI set the gate must run directly", result.stdout, reserved)
    marker.unlink()

    # quiet admits nothing: the gate times out while waiting and says that, not that the build hung.
    (state / "nonslop" / "profile").write_text("quiet\n", encoding="utf-8")
    repo = make_repo(work, "waits", f"[commands]\nbuild = '{stub} test'\n[done]\nrun = ['build']\ngate_timeout_s = 3\n")
    result = gates(repo, env)
    output = result.stdout + result.stderr
    assert result.returncode == 1 and "timed out after 3 s while waiting for memory" in output \
        and "max_heavy 0" in output and not marker.exists(), output
    (state / "nonslop" / "profile").write_text("all-in\n", encoding="utf-8")
    repo = make_repo(work, "hangs", f"[commands]\nbuild = '{stub} hang'\n[done]\nrun = ['build']\ngate_timeout_s = 3\n")
    result = gates(repo, env)
    output = result.stdout + result.stderr
    assert result.returncode == 1 and "timed out after 3 s:" in output and "waiting" not in output, output


def shell_syntax(work: Path) -> None:
    """A gate is run without a shell, so an unquoted operator is a config error, not an argument; a quoted one
    is part of its argument. Only commands that are run are judged, and `gates` does not run [verify].setup."""
    (work / "check.py").write_text("", encoding="utf-8")
    chained = f"both = '{PY} {work / 'check.py'} && {PY} {work / 'nope.py'}'\n"
    repo = make_repo(work, "chained", f"[commands]\n{chained}[done]\nrun = ['both']\n")
    result = gates(repo)
    output = result.stdout + result.stderr
    assert result.returncode == 1 and "[commands].both holds `&&`" in output and "bash -c" in output, output
    quoted = (f"[commands]\n{chained}a = '''{PY} -c \"print('x|y && z')\"'''\nb = \"bash -c 'true && true | cat'\"\n"
              f"never = '{PY} -c \"raise SystemExit(3)\"'\n[done]\nrun = ['a', 'b']\n[verify]\nsetup = ['never']\n")
    repo = make_repo(work, "quoted", quoted)
    result = gates(repo)
    assert result.returncode == 0 and "gates passed" in result.stdout, result.stdout + result.stderr


def run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False)


def nonslop(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(BIN), *args], cwd=repo, capture_output=True, text=True, check=False)


def cli_contract(work: Path, ok: str) -> None:
    # A mistyped call exits 2 (gate: 64, as 2 means park) with its usage on stderr, and runs nothing.
    marker = work / "gate-ran"
    script = work / "touch.py"
    script.write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    repo = make_repo(work, "usage", f"[commands]\ntouch = '{PY} {script}'\n[done]\nrun = ['touch']\n")
    (repo / "brief.md").write_text("# x\n", encoding="utf-8")
    calls = (["init", "--bogus"], ["doctor", "--bogus"], ["check", "--bogus"], ["check", "stray"],
             ["check", "--base"], ["gates", "--bogus"], ["rules", "--bogus"], ["slice", "new", "brief.md", "--bogus"],
             ["slice", "verify", "a", "b"], ["slice", "review", "x", "clean", "--sha"],
             ["slice", "review", "x", "clean", "--bogus"], ["slice", "close", "x", "bogus"], ["slice", "show", "a", "b"],
             ["status", "--bogus"], ["clean", "--bogus"], ["stats", "--jsn"], ["stats", "--since", "x"],
             ["dispatch", "bogus", "x"], ["gate", "--bogus"])
    for args in calls:
        result = nonslop(repo, *args)
        expected = 64 if args[0] == "gate" else 2
        assert result.returncode == expected and f"nonslop {args[0]}" in result.stderr and result.stdout == "", \
            (args, result.returncode, result.stdout, result.stderr)
    assert not marker.exists(), "a usage error must not run the gates"

    result = nonslop(repo, "status", "--no-remote")
    assert result.returncode == 0 and "Traceback" not in result.stderr, result.stdout + result.stderr
    assert "status [--no-remote]" in nonslop(repo, "--help").stdout

    # check --json with a gate: stdout is one JSON document, the gate lines go to stderr.
    result = nonslop(repo, "check", "--json")
    json.loads(result.stdout)
    assert marker.exists() and "nonslop: gates passed" in result.stderr, result.stdout + result.stderr
    repo = make_repo(work, "nogates", f"[commands]\n{ok}")
    result = nonslop(repo, "check", "--json")
    assert isinstance(json.loads(result.stdout), list), result.stdout + result.stderr

    # An invalid .nonslop.toml: one line and exit 1, no traceback; the SessionStart hook does not block.
    repo = make_repo(work, "badtoml", "[done\nrun = 1\n")
    for args in (["doctor"], ["status"], ["gates"], ["check"], ["rules"], ["stats"], ["slice", "show", "x"]):
        result = nonslop(repo, *args)
        assert result.returncode == 1 and result.stderr.startswith("nonslop: .nonslop.toml: ") \
            and "Traceback" not in result.stderr, (args, result.returncode, result.stderr)
    hook_input = json.dumps({"session_id": "s", "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"})
    result = subprocess.run([PY, str(PLUGIN / "scripts" / "session_start.py")], input=hook_input, cwd=repo,
                            capture_output=True, text=True, check=False)
    assert result.returncode != 2 and "Traceback" not in result.stderr, (result.returncode, result.stderr)

    # `rules` outside a wired project fails like `gates` (project_root, load_project); the SessionStart hook stays silent and exits 0 there.
    (work / "unwired-git").mkdir()
    subprocess.run(["git", "init", "-q", str(work / "unwired-git")], check=True)
    # The non-git directory must sit outside this checkout, or the lookup finds its .nonslop.toml.
    plain = tempfile.TemporaryDirectory()
    for ctx in (work / "unwired-git", Path(plain.name)):
        expected = nonslop(ctx, "gates")
        result = nonslop(ctx, "rules")
        assert expected.returncode == 1 and expected.stderr, (ctx, expected.stderr)
        assert result.returncode == 1 and result.stdout == "" and result.stderr == expected.stderr, (ctx, result.returncode, result.stderr)
        hook = subprocess.run([PY, str(PLUGIN / "scripts" / "session_start.py")], input=json.dumps(
            {"session_id": "s", "cwd": str(ctx), "hook_event_name": "SessionStart", "source": "startup"}),
            cwd=ctx, capture_output=True, text=True, check=False)
        assert hook.returncode == 0 and hook.stdout == "", (ctx, hook.returncode, hook.stdout, hook.stderr)
    plain.cleanup()
    repo = make_repo(work, "wired-rules",f"[commands]\n{ok}")
    result = nonslop(repo, "rules")
    assert result.returncode == 0 and result.stdout.strip(), (result.returncode, result.stderr)


def main() -> None:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-gates-"))
    try:
        ok = f"ok = '{PY} -c pass'\n"
        bad = f"bad = '{PY} -c \"raise SystemExit(3)\"'\n"

        repo = make_repo(work, "pass", f"[commands]\n{ok}[done]\nrun = ['ok']\n")
        result = gates(repo)
        assert result.returncode == 0 and "gates passed" in result.stdout, result.stdout + result.stderr

        repo = make_repo(work, "fail", f"[commands]\n{ok}{bad}[done]\nrun = ['ok', 'bad']\n")
        result = gates(repo)
        assert result.returncode == 1 and "gate 'bad' failed" in result.stdout, result.stdout + result.stderr
        assert "gates passed" not in result.stdout

        repo = make_repo(work, "empty", f"[commands]\n{ok}[done]\nrun = []\n")
        result = gates(repo)
        assert result.returncode == 1 and "no gates configured" in result.stdout, result.stdout + result.stderr
        assert "gates passed" not in result.stdout

        # [verify].run wins: the failing gate is only in [done].run.
        repo = make_repo(work, "verify", f"[commands]\n{ok}{bad}[verify]\nrun = ['ok']\n[done]\nrun = ['bad']\n")
        result = gates(repo)
        assert result.returncode == 0, "[verify].run must be used over [done].run: " + result.stdout
        repo = make_repo(work, "done", f"[commands]\n{ok}{bad}[done]\nrun = ['bad']\n")
        assert gates(repo).returncode == 1, "[done].run must be the fallback"

        # Wrong types are one error naming the table and key, never a traceback or a gate run per character.
        for name, toml, error in (
                ("verify-str", f"[commands]\n{ok}[verify]\nrun = 'ok'\n", "[verify].run must be a list of command names"),
                ("done-str", f"[commands]\n{ok}[done]\nrun = 'ok'\n", "[done].run must be a list of command names"),
                ("cmd-int", "[commands]\ntest = 5\n[done]\nrun = ['test']\n", "[commands].test must be a command string")):
            repo = make_repo(work, name, toml)
            for result in (gates(repo), nonslop(repo, "doctor"), nonslop(repo, "check")):
                output = result.stdout + result.stderr
                assert result.returncode != 0 and error in output and "Traceback" not in output, (name, output)
        repo = make_repo(work, "verify-int", f"verify = 5\n[commands]\n{ok}[done]\nrun = ['ok']\n")
        result = gates(repo)
        output = result.stdout + result.stderr
        assert result.returncode == 1 and "[verify] must be a table" in output and "Traceback" not in output, output
        repo = make_repo(work, "missing", f"[commands]\n{ok}[verify]\nrun = ['nope']\n")
        result = gates(repo)
        assert "listed in [verify].run but [commands].nope is empty" in result.stdout, result.stdout

        # A gate that passed once on this commit still runs again.
        counter = work / "count"
        counter.write_text("", encoding="utf-8")
        bump = work / "bump.py"
        bump.write_text(f"open({str(counter)!r}, 'a').write('x')\n", encoding="utf-8")
        repo = make_repo(work, "again", f"[commands]\nbump = '{PY} {bump}'\n[done]\nrun = ['bump']\n")
        assert gates(repo).returncode == 0 and gates(repo).returncode == 0
        assert counter.read_text(encoding="utf-8") == "xx", "a second call must run the gate again"

        # run_all.py: a failing file does not stop the files after it; no files is a failure.
        fake = work / "fake"
        (fake / "tests").mkdir(parents=True)
        shutil.copy(ROOT / "tests" / "run_all.py", fake / "tests" / "run_all.py")
        runner = [PY, str(fake / "tests" / "run_all.py")]
        assert run(runner).returncode == 1, "no test files must fail"
        (fake / "tests" / "test_a.py").write_text("pass\n", encoding="utf-8")
        (fake / "tests" / "test_b.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        (fake / "tests" / "test_c.py").write_text(f"open({str(work / 'c-ran')!r}, 'w').close()\n", encoding="utf-8")
        result = run(runner)
        assert result.returncode == 1, result.stdout
        assert "FAIL  test_b.py" in result.stdout and "pass  test_a.py" in result.stdout, result.stdout
        assert (work / "c-ran").exists(), "files after a failing one must still run"
        (fake / "tests" / "test_b.py").write_text("pass\n", encoding="utf-8")
        assert run(runner).returncode == 0

        # Asking for help is not an error; no command or an unknown one still is.
        for ask in (["--help"], ["-h"], ["help"]):
            result = run([PY, str(BIN), *ask])
            assert result.returncode == 0 and "nonslop init" in result.stdout, (ask, result.returncode, result.stdout)
        for wrong in ([], ["bogus"]):
            result = run([PY, str(BIN), *wrong])
            assert result.returncode == 2 and "nonslop init" in result.stdout, (wrong, result.returncode, result.stdout)

        cli_contract(work, ok)
        shell_syntax(work)
        heavy_gates(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


main()
