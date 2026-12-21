"""`nonslop doctor`'s advice: Gradle and cargo memory settings against the machine's job sizes, and the Claude Code
compaction settings, each in a fixture project with HOME, the XDG dirs, GRADLE_USER_HOME, CARGO_HOME and /proc
in a temp dir.
Run: python3 tests/test_advice.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import PLUGIN, run

CLI = PLUGIN / "cli" / "nonslop"
LINUX = sys.platform.startswith("linux")
CPUS = os.cpu_count() or 1
CANARY = "do-not-echo-0123456789"  # stands for a credential in a settings file
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:900]}")


class Fixture:
    """One wired git project with its own home, XDG, Gradle and cargo dirs and a fake 64G meminfo."""

    def __init__(self, work: Path) -> None:
        self.work = Path(tempfile.mkdtemp(dir=work))
        self.repo, self.home = self.work / "repo", self.work / "home"
        bin_dir = self.work / "bin"  # git only: doctor must not find the machine's `claude`
        for path in (self.repo, self.home, bin_dir):
            path.mkdir()
        (bin_dir / "git").symlink_to(shutil.which("git"))
        self.env = {"PATH": str(bin_dir), "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.work / "config"),
                    "XDG_STATE_HOME": str(self.work / "state"), "GRADLE_USER_HOME": str(self.work / "gradle"),
                    "CARGO_HOME": str(self.work / "cargo"), "NONSLOP_MACHINE_PROC": str(self.work / "proc")}
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self.write("repo/.nonslop.toml", "")
        self.settings("home/.claude/settings.json", autoCompactWindow=250000)  # so compaction says nothing
        self.write("proc/meminfo", f"MemTotal: {64 * 1024 ** 2} kB\nMemAvailable: {60 * 1024 ** 2} kB\n")

    def write(self, name: str, text: str) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def settings(self, name: str, **data: object) -> None:
        self.write(name, json.dumps(data))

    def doctor(self, **env: str) -> tuple[int, str, str]:
        """(exit code, the advice lines, everything printed)."""
        done = subprocess.run([sys.executable, str(CLI), "doctor"], cwd=self.repo, env={**self.env, **env},
                              capture_output=True, text=True, check=False, timeout=120)
        head = done.stdout.split("--- slopstop")[0]
        advice = head[head.index("\n", head.index("\nplugin ") + 1) + 1:] if "\nplugin " in head else head
        return done.returncode, advice, done.stdout + done.stderr


HEAPS = "org.gradle.jvmargs=-Xmx12g -Dfile.encoding=UTF-8\nkotlin.daemon.jvmargs=-Xmx6g\n"


def test_gradle(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/gradlew", "")
    box.write("repo/gradle.properties", HEAPS + "org.gradle.workers.max=4\n")
    code, out, _ = box.doctor()
    check("12g + 6g against 14G warns with the numbers", "= 18.0G is above the gradle size 14.0G" in out, out)
    check("the replacement lines fit in 14G", "org.gradle.jvmargs=-Xmx9557m" in out
          and "kotlin.daemon.jvmargs=-Xmx4778m" in out and 9557 + 4778 <= 14 * 1024, out)
    check("the other way out names machine.toml", "raise sizes.gradle in" in out and "machine.toml" in out, out)
    check("other arguments are not echoed", "file.encoding" not in out, out)

    box.write("repo/gradle.properties", "org.gradle.jvmargs=-Xmx8g\nkotlin.daemon.jvmargs=-Xmx4g\n"
                                        "org.gradle.workers.max=4\n")
    code, out, _ = box.doctor()
    check("values that fit with workers.max=4 print nothing", code == 0 and out == "", out)

    box.write("gradle/gradle.properties", "# mine\norg.gradle.jvmargs = -Xmx1g \\\n  -XX:+UseG1GC -Xmx11G\n")
    _, out, _ = box.doctor()
    check("the user file wins, continuation lines join, the last -Xmx counts", "= 15.0G is above" in out, out)
    box.write("gradle/gradle.properties", "org.gradle.jvmargs:-Xmx15728640k\nkotlin.daemon.jvmargs -Xms1g\n")
    box.write("repo/gradle.properties", f"kotlin.daemon.jvmargs=-Xmx{15 * 1024 ** 3}\norg.gradle.workers.max=4\n")
    _, out, _ = box.doctor()
    check("an unset -Xmx is not counted", "-Xmx 15.0G (org.gradle.jvmargs) = 15.0G" in out
          and "org.gradle.jvmargs=-Xmx14g" in out and "kotlin" not in out, out)
    (box.work / "gradle" / "gradle.properties").unlink()
    _, out, _ = box.doctor()
    check("plain bytes are read", "-Xmx 15.0G (kotlin.daemon.jvmargs)" in out, out)

    box.write("repo/gradle.properties", "org.gradle.workers.max=8\n")
    _, out, _ = box.doctor()
    check("workers above size / 2G are warned", "= 8 workers is above 7" in out
          and "org.gradle.workers.max=7\n" in out, out)
    box.write("repo/gradle.properties", "")
    box.write("config/nonslop/machine.toml", "[sizes]\ngradle = \"1G\"\n")
    _, out, _ = box.doctor()
    check("unset workers.max counts the CPUs, and the limit is at least 1",
          ("org.gradle.workers.max is unset" in out and "org.gradle.workers.max=1\n" in out) == (CPUS > 1), out)


def test_cargo(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/Cargo.toml", "")
    box.write("repo/.cargo/config.toml", "[build]\njobs = 16\n")
    _, out, _ = box.doctor()
    check("jobs = 16 against 4G warns", "16 jobs" in out and "cargo size 4.0G" in out, out)
    check("it prints the table that fits and mentions -j",
          "[build]\n          jobs = 4\n" in out and "-j 4" in out and "raise sizes.cargo in" in out, out)
    box.write("repo/.cargo/config.toml", "[build]\njobs = 4\n")
    code, out, _ = box.doctor()
    check("jobs = 4 prints nothing", code == 0 and out == "", out)
    _, out, _ = box.doctor(CARGO_BUILD_JOBS="16")
    check("CARGO_BUILD_JOBS wins over the file", "16 jobs (CARGO_BUILD_JOBS)" in out, out)
    box.write("repo/.cargo/config.toml", "[build]\njobs = 16\n")
    _, out, _ = box.doctor(CARGO_BUILD_JOBS="4")
    check("CARGO_BUILD_JOBS wins also when it fits", out == "", out)

    (box.repo / ".cargo" / "config.toml").unlink()
    box.write("cargo/config.toml", "[build]\njobs = 12\n")
    _, out, _ = box.doctor()
    check("the user config is read when the project has none", "12 jobs" in out, out)
    box.write("config/nonslop/machine.toml", "[sizes]\ncargo = \"1G\"\n")
    for value, jobs in (('"default"', CPUS), ("-1", max(1, CPUS - 1))):
        box.write("cargo/config.toml", f"[build]\njobs = {value}\n")
        _, out, _ = box.doctor()
        check(f"jobs = {value} is {jobs}", (f"{jobs} jobs" in out) == (jobs > 1) and (jobs > 1 or out == ""), out)


def test_build_scope(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/.cargo/config.toml", "[build]\njobs = 16\n")
    box.write("repo/gradle.properties", HEAPS)
    _, out, _ = box.doctor()
    check("a project using neither tool gets no build advice", out == "", out)
    box.write("repo/.nonslop.toml", "[commands]\nt = \"timeout 60 cargo test\"\n[done]\nrun = [\"t\"]\n")
    _, out, _ = box.doctor()
    check("a cargo gate is enough, and only for cargo", "cargo: 16 jobs" in out and "gradle" not in out, out)

    box.write("config/nonslop/machine.toml", "[sizes]\ncargo = \"62G\"\n")
    _, out, _ = box.doctor()
    check("a size above MemTotal - keep_free cannot start",
          "a cargo build cannot start under profile all-in: sizes.cargo 62.0G" in out, out)
    (box.work / "config" / "nonslop" / "machine.toml").unlink()
    box.write("state/nonslop/profile", "quiet\n")
    _, out, _ = box.doctor()
    check("max_heavy 0 cannot start", "under profile quiet: max_heavy is 0" in out, out)


def test_compaction(work: Path) -> None:
    box = Fixture(work)
    user = "home/.claude/settings.json"
    note = "note      compaction: no auto-compact window is set"

    (box.work / user).unlink()
    _, out, _ = box.doctor()
    check("no window gives the note with the user file and /autocompact", note in out
          and f'"autoCompactWindow": 250000 to {box.home}/.claude/settings.json' in out
          and "/autocompact 250k" in out and str(box.repo) not in out, out)
    for name, data in [("autoCompactWindow", {"autoCompactWindow": 250000}),
                       ("a settings env window", {"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "250k"}}),
                       ("a per-model window", {"modelSettings": {"m": {"autoCompactWindow": 250000}}}),
                       ("an auto per-model window", {"modelSettings": {"m": {"autoCompactWindow": "auto"}}})]:
        box.settings(user, **data)
        code, out, _ = box.doctor()
        check(f"{name}: no advice at all", code == 0 and out == "", out)
    box.settings(user, autoCompactWindow="250000")
    _, out, _ = box.doctor()
    check("a string autoCompactWindow is unset", note in out, out)
    (box.work / user).unlink()
    _, out, _ = box.doctor(CLAUDE_CODE_AUTO_COMPACT_WINDOW="250000")
    check("an environment window: no note", out == "", out)

    box.settings(user, autoCompactWindow=250000)
    pct = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE is set in"
    _, out, _ = box.doctor(CLAUDE_AUTOCOMPACT_PCT_OVERRIDE="45")
    check("the percentage override in the environment is warned", f"{pct} the environment" in out
          and "subagents" in out and "remove it" in out, out)
    box.settings("repo/.claude/settings.local.json", env={"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "45"})
    _, out, _ = box.doctor()
    check("the percentage override in a settings env is warned", pct in out and "settings.local.json" in out, out)
    box.settings("repo/.claude/settings.local.json", env={"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": ""})
    _, out, _ = box.doctor(CLAUDE_AUTOCOMPACT_PCT_OVERRIDE="45")
    check("no percentage override, no warning: an empty settings env cancels it", out == "", out)

    box.settings(user, autoCompactWindow=250000, autoCompactEnabled=False)
    (box.repo / ".claude" / "settings.local.json").unlink()
    _, out, _ = box.doctor()
    check("autoCompactEnabled false is warned", "autoCompactEnabled is false" in out, out)
    box.settings("repo/.claude/settings.json", autoCompactEnabled=True)
    _, out, _ = box.doctor()
    check("a project's true over the user's false: no warning", out == "", out)
    (box.repo / ".claude" / "settings.json").unlink()

    low = "before nonslop's save-the-state note"
    box.settings(user, autoCompactWindow=183000)
    _, out, _ = box.doctor()
    check("183000 compacts at the assumed 150000: warned with the smallest window that works",
          low in out and "set at least 183001" in out, out)
    box.settings(user, autoCompactWindow=183001)
    _, out, _ = box.doctor()
    check("183001 is high enough", out == "", out)
    _, out, _ = box.doctor(CLAUDE_CODE_AUTO_COMPACT_WINDOW="100")
    check("the environment window wins and is read as at least 100000",
          "CLAUDE_CODE_AUTO_COMPACT_WINDOW 100000 in the environment" in out, out)
    box.settings("repo/.claude/settings.json", autoCompactWindow=120000)
    _, out, _ = box.doctor()
    check("the project's window wins over the user's", low in out and "120000" in out, out)
    (box.repo / ".claude" / "settings.json").unlink()
    box.write("repo/.nonslop.toml", "[context]\nbudget_tokens = 200000\n")
    _, out, _ = box.doctor()
    check("an explicit budget is the one compared", low in out and "set at least 233001" in out, out)
    box.settings(user, autoCompactWindow=100000)
    box.write("repo/.nonslop.toml", "[context]\nbudget_tokens = 0\n")
    _, out, _ = box.doctor()
    check("budget_tokens = 0 skips the check", out == "", out)

    box.settings(user, autoCompactEnabled=False, env={"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "45"})
    _, out, _ = box.doctor(CLAUDE_CODE_REMOTE="true")
    check("a remote session gets no compaction advice", out == "", out)

    box.settings(user, apiKeyHelper=CANARY, autoCompactEnabled=False, autoCompactWindow=100000,
                 env={"ANTHROPIC_API_KEY": CANARY, "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": CANARY},
                 modelSettings={CANARY: {"autoCompactWindow": 100000}})
    box.write("repo/.nonslop.toml", "")
    box.write("repo/gradlew", "")
    box.write("repo/gradle.properties", f"token={CANARY}\norg.gradle.jvmargs=-Xmx99g -Dk={CANARY}\n")
    _, out, everything = box.doctor()
    check("a token in a settings or properties file is never printed",
          out.count("WARNING") >= 4 and CANARY not in everything, everything)


def test_exit_code(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/gradlew", "")
    box.write("repo/Cargo.toml", "")
    box.write("repo/gradle.properties", "org.gradle.workers.max=1\n")
    box.write("repo/.cargo/config.toml", "[build]\njobs = 1\n")
    clean, out, _ = box.doctor()
    check("the clean fixture prints no advice", out == "", out)
    box.write("repo/gradle.properties", HEAPS)
    code, out, _ = box.doctor()
    check("advice leaves the exit code as it was", code == clean and "WARNING" in out, (code, out))
    box.write("repo/gradle.properties", "org.gradle.workers.max=1\n")
    for name, text in [("repo/gradle.properties", "a=\\u12\n"),
                       ("gradle/gradle.properties", None),  # a directory: unreadable
                       ("repo/.cargo/config.toml", f"[build\n# {CANARY}\n"),
                       ("cargo/config.toml", "\udcff"),
                       ("home/.claude/settings.json", f"{{\"a\": \"{CANARY}\","),
                       ("repo/.claude/settings.json", "[1]"),
                       ("config/nonslop/machine.toml", f"sizes = \"{CANARY}\""),
                       ("state/nonslop/profile", "nope\n"),
                       ("proc/meminfo", "nothing\n")]:
        path = box.work / name
        before = path.read_bytes() if path.is_file() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.mkdir()
        else:
            path.write_bytes(text.encode("utf-8", "surrogateescape"))
        if name == "cargo/config.toml":  # read only when the project sets no jobs
            (box.repo / ".cargo" / "config.toml").rename(box.work / "kept.toml")
        code, out, everything = box.doctor()
        noted = [line for line in out.splitlines() if line.startswith("note ") and str(path) in line]
        check(f"malformed {name}: one note naming it, the same exit code, nothing echoed",
              code == clean and len(noted) == 1 and CANARY not in everything and "Traceback" not in everything,
              (code, everything))
        if name == "cargo/config.toml":
            (box.work / "kept.toml").rename(box.repo / ".cargo" / "config.toml")
        if text is None:
            path.rmdir()
        elif before is None:
            path.unlink()
        else:
            path.write_bytes(before)


def test_implausible(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/gradlew", "")
    box.write("repo/Cargo.toml", "")
    fine = {"repo/gradle.properties": "org.gradle.workers.max=1\n", "repo/.cargo/config.toml": "[build]\njobs = 1\n"}
    for name, text in fine.items():
        box.write(name, text)
    clean, _, _ = box.doctor()
    nines, long = "9" * 400, "9" * 5000

    def survives(name: str, **env: str) -> str:
        code, out, everything = box.doctor(**env)
        check(f"{name}: the same exit code and no traceback", code == clean and "Traceback" not in everything,
              (code, everything[-900:]))
        return out

    for label, value in (("-Xmx of 400 digits", nines + "g"), ("-Xmx of 5000 digits", long + "g")):
        box.write("repo/gradle.properties", f"org.gradle.jvmargs=-Xmx20g -Xmx{value}\norg.gradle.workers.max=1\n")
        check(f"{label} counts as unset", survives(label) == "", label)
    box.write("repo/gradle.properties", f"org.gradle.workers.max={long}\n")
    survives("workers.max of 5000 digits")
    box.write("repo/gradle.properties", fine["repo/gradle.properties"])
    (box.work / "home" / ".claude" / "settings.json").unlink()
    note = "no auto-compact window is set"
    check("a huge window in the shell is unset", note in survives("shell window", CLAUDE_CODE_AUTO_COMPACT_WINDOW=long), "")
    box.settings("home/.claude/settings.json", env={"CLAUDE_CODE_AUTO_COMPACT_WINDOW": long})
    check("a huge window in a settings env is unset", note in survives("settings env window"), "")
    for label, window in (("a window under 100000", 1000), ("a huge window", int(nines))):
        box.settings("home/.claude/settings.json", autoCompactWindow=window,
                     modelSettings={"m": {"autoCompactWindow": window}})
        out = survives(label)
        check(f"{label} is unset", note in out and "compacts near" not in out, out)
    box.settings("home/.claude/settings.json", autoCompactWindow=100000)
    box.write("repo/.nonslop.toml", f"[context]\nbudget_tokens = 0x{'f' * 5000}\n")
    survives("a huge budget_tokens")
    box.write("repo/.nonslop.toml", "")
    box.settings("home/.claude/settings.json", autoCompactWindow=250000)

    (box.repo / ".cargo" / "config.toml").unlink()
    survives("CARGO_BUILD_JOBS of 5000 digits", CARGO_BUILD_JOBS=long)
    box.write("repo/.cargo/config.toml", f"[build]\njobs = 0x{'f' * 5000}\n")
    survives("a huge hex jobs")
    box.write("repo/.cargo/config.toml", fine["repo/.cargo/config.toml"])

    deep = "[" * 100_000
    for name, text in [("config/nonslop/machine.toml", f'[sizes]\ngradle = "{nines}G"\n'),
                       ("config/nonslop/machine.toml", "a = " + deep),
                       ("home/.claude/settings.json", '{"a": ' + deep),
                       ("cargo/config.toml", "a = " + deep)]:
        path = box.write(name, text)
        if name == "cargo/config.toml":
            (box.repo / ".cargo" / "config.toml").unlink()
        out = survives(f"{name} {text[:12]!r}")
        noted = [line for line in out.splitlines() if line.startswith("note ") and str(path) in line]
        check(f"{name} {text[:12]!r}: one note naming it", len(noted) == 1, out)
        path.unlink()
        box.write("repo/.cargo/config.toml", fine["repo/.cargo/config.toml"])
        box.settings("home/.claude/settings.json", autoCompactWindow=250000)


def test_properties(work: Path) -> None:
    box = Fixture(work)
    box.write("repo/gradlew", "")
    path = box.repo / "gradle.properties"
    path.write_bytes("# \u0145 org.gradle.jvmargs=-Xmx99g\norg.gradle.workers.max=1\n".encode())
    _, out, _ = box.doctor()
    check("byte 0x85 in a comment does not end the line", out == "", out)
    path.write_bytes("org.gradle.jvmargs=-Dn=\u00c5 -Xmx20g\r\norg.gradle.workers.max=1\r".encode())
    _, out, _ = box.doctor()
    check("byte 0x85 in a value does not end the line", "= 20.0G is above" in out, out)
    path.write_bytes(b"org.gradle.workers.max=1\norg.gradle.jvmargs=-Xmx20g \\")
    _, out, _ = box.doctor()
    check("a continuation on the last line keeps the line", "= 20.0G is above" in out, out)


def test_markers(work: Path) -> None:
    for marker in ("build.gradle", "build.gradle.kts"):
        box = Fixture(work)
        box.write(f"repo/{marker}", "")
        box.write("repo/gradle.properties", HEAPS)
        _, out, _ = box.doctor()
        check(f"{marker} marks a gradle project", "gradle: -Xmx" in out, out)
    for table in ("done", "verify"):
        box = Fixture(work)
        box.write("repo/.nonslop.toml", f'[commands]\nt = "timeout 60 ./gradlew test"\n[{table}]\nrun = ["t"]\n')
        box.write("repo/gradle.properties", HEAPS)
        _, out, _ = box.doctor()
        check(f"a gradle gate in [{table}] is enough", "gradle: -Xmx" in out, out)


def body(work: Path) -> None:
    if LINUX:
        test_gradle(work)
        test_cargo(work)
        test_build_scope(work)
        test_markers(work)
        test_properties(work)
        test_implausible(work)
        test_exit_code(work)
    test_compaction(work)


sys.exit(run("advice-", body, lambda: (passed, failed)))
