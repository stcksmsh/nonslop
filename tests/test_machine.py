"""`nonslop machine` and `nonslop heavy` with temp XDG dirs and a fake meminfo and PSI: profile switching, each
admission rule, two racing --no-wait calls, pruning a SIGKILLed job, the exit code and release, and the systemd scope.
Run: python3 tests/test_machine.py
"""
import fcntl
import importlib
import json
import os
import re
import signal
import subprocess
import sys
import termios
import time
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
machine = importlib.import_module("machine")

CLI = PLUGIN / "cli" / "nonslop"
GB = 1024 ** 3
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


class Box:
    """Temp XDG dirs and a fake /proc with meminfo and pressure/memory, for this process and the CLI."""

    def __init__(self, work: Path) -> None:
        self.proc = work / "proc"
        (self.proc / "pressure").mkdir(parents=True)
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(work / "config"), "XDG_STATE_HOME": str(work / "state"),
                    "NONSLOP_MACHINE_PROC": str(self.proc)}
        os.environ.update(XDG_CONFIG_HOME=self.env["XDG_CONFIG_HOME"], XDG_STATE_HOME=self.env["XDG_STATE_HOME"])
        machine.PROC = self.proc
        self.jobs = work / "state" / "nonslop" / "heavy.json"
        self.mem(30, 20)
        self.psi(0.0)

    def mem(self, total_gb: float, available_gb: float) -> None:
        (self.proc / "meminfo").write_text(f"MemTotal: {int(total_gb * 1024 ** 2)} kB\nMemFree: 1 kB\n"
                                           f"MemAvailable: {int(available_gb * 1024 ** 2)} kB\n", encoding="utf-8")

    def psi(self, avg10: float) -> None:
        (self.proc / "pressure" / "memory").write_text(
            f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n",
            encoding="utf-8")

    def cli(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(CLI), *args], env=self.env, capture_output=True, text=True,
                              timeout=timeout, check=False)

    def popen(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, str(CLI), *args], env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)

    def reservations(self) -> dict:
        return json.loads(self.jobs.read_text(encoding="utf-8") or "{}") if self.jobs.exists() else {}


def test_profiles(box: Box) -> None:
    result = box.cli("machine")
    check("machine with no config shows the all-in default", result.returncode == 0
          and "profile   all-in  keep_free 3G  max_heavy 8" in result.stdout, result.stdout + result.stderr)
    result = box.cli("machine", "use", "vm")
    check("machine use vm exits 0", result.returncode == 0, result.stderr)
    result = box.cli("machine")
    check("machine then shows profile vm with keep_free 10G",
          result.returncode == 0 and "profile   vm  keep_free 10G  max_heavy 1" in result.stdout, result.stdout)
    check("machine shows MemAvailable and PSI from the injected files",
          "MemAvailable 20.0G of 30.0G" in result.stdout and "some avg10 0.00" in result.stdout, result.stdout)
    result = box.cli("machine", "use", "nope")
    check("machine use nope exits 2 and lists the valid names", result.returncode == 2
          and "all-in, vm, shared, quiet" in result.stderr, (result.returncode, result.stderr))
    check("the unknown name left profile vm active", "profile   vm" in box.cli("machine").stdout)
    check("machine.toml is not written unasked", not machine.config_path().exists())
    result = box.cli("machine", "profiles")
    check("machine profiles marks the active one", "* vm" in result.stdout and "  quiet" in result.stdout, result.stdout)
    result = box.cli("machine", "init")
    check("machine init writes the defaults", result.returncode == 0
          and machine.config_path().read_text(encoding="utf-8") == machine.DEFAULTS, result.stdout + result.stderr)
    machine.config_path().write_text("[profile.vm]\nkeep_free = \"12G\"\nmax_heavy = 1\n", encoding="utf-8")
    result = box.cli("machine", "init")
    check("machine init keeps an existing file", "keep" in result.stdout
          and "12G" in machine.config_path().read_text(encoding="utf-8"), result.stdout)
    check("a file's profile overrides the preset of that name", "keep_free 12G" in box.cli("machine").stdout)
    machine.config_path().write_text("[profile.vm\n", encoding="utf-8")
    result = box.cli("machine")
    check("malformed machine.toml exits 2 naming the file", result.returncode == 2
          and str(machine.config_path()) in result.stderr, (result.returncode, result.stderr))
    result = box.cli("heavy", "--", "true")
    check("heavy with a malformed machine.toml exits 2 too", result.returncode == 2, result.stderr)
    machine.config_path().write_text("[profile.vm]\nkeep_free = \"lots\"\nmax_heavy = 1\n", encoding="utf-8")
    result = box.cli("machine")
    check("a keep_free that is not a size exits 2", result.returncode == 2 and "keep_free" in result.stderr, result.stderr)
    machine.config_path().unlink()
    box.cli("machine", "use", "all-in")


def job(size_gb: float, age: float, running: bool = True) -> dict:
    return {"size": int(size_gb * GB), "since": time.time() - age, "running": running}


def test_admission(box: Box) -> None:
    _, profiles = machine.load_config()
    all_in, vm = profiles["all-in"], profiles["vm"]
    now = time.time()
    box.mem(30, 10)
    reason = machine.refusal(all_in, 8 * GB, [], now)
    check("refused when MemAvailable - S < keep_free (10G - 8G < 3G)", reason is not None and "keep_free" in reason, reason)
    check("admitted when MemAvailable - S >= keep_free (10G - 7G = 3G)", machine.refusal(all_in, 7 * GB, [], now) is None)
    box.mem(30, 25)
    reason = machine.refusal(vm, 1 * GB, [job(4, 3600)], now)
    check("refused at max_heavy", reason is not None and "max_heavy 1" in reason, reason)
    check("a waiting job does not count toward max_heavy", machine.refusal(vm, 1 * GB, [job(4, 0, running=False)], now) is None)
    box.mem(30, 20)
    reason = machine.refusal(all_in, 4 * GB, [job(14, 10)], now)
    check("refused while a younger job's size still counts (20G - 4G - 14G < 3G)",
          reason is not None and "reserved by jobs under" in reason, reason)
    check("admitted once that job is past 2 minutes", machine.refusal(all_in, 4 * GB, [job(14, 121)], now) is None)
    pressured = {**all_in, "max_pressure": 10}
    box.psi(25.0)
    reason = machine.refusal(pressured, 1 * GB, [], now)
    check("refused when PSI some avg10 is above max_pressure", reason is not None and "PSI" in reason, reason)
    box.psi(10.0)
    check("admitted at max_pressure", machine.refusal(pressured, 1 * GB, [], now) is None)
    check("admitted otherwise", machine.refusal(all_in, 4 * GB, [job(2, 3600)], now) is None)
    check("kind from argv[0]", [machine.kind_of(p) for p in ("./gradlew", "/usr/bin/gradle", "cargo", "make")]
          == ["gradle", "gradle", "cargo", "default"])


def test_small_machine(box: Box) -> None:
    """With no machine.toml the shipped sizes fit the machine; a value in the file is used as written."""
    box.cli("machine", "use", "all-in")
    for total, available in ((16, 12), (8, 6)):
        box.mem(total, available)
        for kind in ("gradle", "cargo"):
            result = box.cli("heavy", "--no-wait", "--kind", kind, "--", "true")
            check(f"a {kind} job is admitted on {total} GB with {available} GB available", result.returncode == 0,
                  (result.returncode, result.stderr))

    def values() -> tuple:
        sizes, profiles = machine.load_config()
        return (*(sizes[kind] / GB for kind in ("gradle", "cargo", "default")),
                *(profiles[name]["keep_free"] / GB for name in ("all-in", "vm", "shared")))

    for total, expected in ((32, (14, 4, 4, 3, 10, 8)), (28, (14, 4, 4, 3, 10, 8)), (16, (8, 4, 4, 2, 10, 8)),
                            (8, (4, 2, 2, 1, 10, 8))):
        box.mem(total, total)
        check(f"the shipped numbers on {total} GB are {expected}", values() == expected, values())
    box.mem(15.5, 12)
    check("a share that is no whole number is rounded down", machine.load_config()[0]["gradle"] <= 7.75 * GB,
          machine.load_config()[0])

    box.mem(16, 12)
    result = box.cli("machine", "init")
    written = machine.config_path().read_text(encoding="utf-8")
    check("machine init writes this machine's values", result.returncode == 0 and 'gradle = "8G"' in written
          and 'keep_free = "2G"' in written and 'keep_free = "10G"' in written, written)
    machine.config_path().write_text('[sizes]\ngradle = "15G"\n', encoding="utf-8")
    check("a user's size is not scaled", values()[:2] == (15, 4), values())
    result = box.cli("heavy", "--no-wait", "--kind", "gradle", "--", "true")
    path = os.path.realpath(machine.config_path())
    check("can never start names the size, the key, the file and the profile", result.returncode == 2
          and all(part in result.stderr for part in ("a 15.0G job can never start", f"Lower sizes.gradle in {path}",
                                                     "profile.all-in.keep_free", "leave profile all-in"))
          and "enforce" not in result.stderr, result.stderr)
    result = box.cli("heavy", "--no-wait", "--size", "15.5G", "--", "true")
    check("with --size it says to lower that", result.returncode == 2 and "Lower --size, or" in result.stderr,
          result.stderr)
    machine.config_path().write_text('[profile.all-in]\nkeep_free = "16G"\nmax_heavy = 1\n', encoding="utf-8")
    result = box.cli("heavy", "--no-wait", "--size", "1G", "--", "true")
    check("when keep_free alone is at least MemTotal, it is named and the size is not", result.returncode == 2
          and "keep_free 16G (profile all-in) is at least MemTotal 16.0G" in result.stderr
          and "Lower profile.all-in.keep_free" in result.stderr and "--size," not in result.stderr, result.stderr)
    machine.config_path().unlink()

    (box.proc / "meminfo").unlink()
    result = box.cli("machine", "profiles")
    check("without meminfo the shipped numbers are listed", result.returncode == 0
          and "keep_free 3G" in result.stdout, result.stdout + result.stderr)
    check("and the sizes are the shipped ones", machine.load_config()[0]["gradle"] == 14 * GB, machine.load_config()[0])
    box.mem(30, 20)


def test_heavy_kind() -> None:
    table = {"./gradlew test": "gradle", "./gradlew": "gradle", "/opt/gradle/bin/gradle build": "gradle",
             "mvn package": "default", "mvn -q verify": "default", "timeout 600 ./gradlew test": "gradle",
             "env FOO=1 cargo test": "cargo", "FOO=1 cargo test": "cargo", "cargo +nightly test": "cargo",
             "./gradlew --stop": None, "./gradlew --version": None, "./gradlew --help": None,
             "cargo fmt": None, "cargo --version": None, "cargo metadata": None, "cargo": None, "git status": None,
             "nonslop heavy -- ./gradlew test": None, "": None,
             "command -v gradle": None, "command -V ./gradlew": None, "command ./gradlew test": "gradle",
             "./gradlew -q --version": None, "./gradlew --version build": "gradle", "mvn -q -v": None,
             "cargo --manifest-path a/Cargo.toml test": "cargo", "cargo --color always build": "cargo",
             "cargo -Z unstable-options check": "cargo", "cargo --config k=v run": "cargo",
             "cargo -C sub test": "cargo", "cargo --explain E0499": None}
    reports = ["./gradlew tasks", "./gradlew help", "gradle projects", "./gradlew properties",
               "./gradlew dependencies", "./gradlew dependencyInsight --dependency guava --configuration api",
               "./gradlew buildEnvironment", "./gradlew :app:dependencies --configuration compileClasspath",
               "./gradlew -p sub --console plain tasks --all", "./gradlew help --task build",
               "./gradlew tasks help", "mvn help:effective-pom", "mvn dependency:tree",
               "mvn -q -pl core -f p.xml dependency:list", "mvn help:help dependency:tree -Dverbose"]
    table.update(dict.fromkeys(reports))
    table.update({"xargs ./gradlew tasks": "gradle", "xargs -n 1 mvn dependency:tree": "default",
                  "./gradlew tasks build": "gradle", "./gradlew build tasks": "gradle",
                  "./gradlew :app:dependencies :app:test": "gradle", "./gradlew --configuration tasks build": "gradle",
                  "./gradlew tasks $EXTRA": "gradle", "./gradlew tasks --configuration $EXTRA": "gradle",
                  "./gradlew --unknown value tasks": "gradle", "mvn dependency:tree package": "default",
                  "mvn dependency:copy-dependencies": "default", "mvn tasks": "default", "./gradlew -p tasks": "gradle"})
    for sub in ("build", "test", "check", "clippy", "run", "bench", "doc", "nextest"):
        table[f"cargo {sub}"] = "cargo"
    for command, kind in table.items():
        got = machine.heavy_kind(command.split())
        check(f"heavy_kind({command!r}) is {kind}", got == kind, got)
    runs = machine.find_runs(["find", ".", "-execdir", "./gradlew", "test", ";", "-exec", "cat", "{}", "+"])
    check("find_runs gives each -exec command up to its terminator", runs == [["./gradlew", "test"], ["cat", "{}"]], runs)
    for command, name in {"cargo --manifest-path a/Cargo.toml test --release": "cargo test",
                          "cargo +nightly -Z x build": "cargo build", "./gradlew --info test -x lint": "./gradlew test",
                          "mvn -q package": "mvn package", "gradle": "gradle",
                          "./gradlew -x lint test": "./gradlew test", "./gradlew --tests Foo test": "./gradlew test",
                          "gradle -p sub build": "gradle build", "gradle -P k=v -D a=b -Pc=d check": "gradle check",
                          "gradle --init-script i.gradle -I j.gradle -c s.gradle -b b.gradle build": "gradle build",
                          "gradle -s build": "gradle build", "mvn -pl core package": "mvn package",
                          "mvn -f p.xml -s s.xml -P prof -D x=1 -Dy=2 -rf :core -T 4 install": "mvn install",
                          "mvn --projects core --threads 2C verify": "mvn verify",
                          "gradle --console plain --warning-mode all build": "gradle build",
                          "./gradlew -g home --gradle-user-home h2 test": "./gradlew test",
                          "mvn -gs g.xml --global-settings h.xml package": "mvn package",
                          "mvn -t t.xml --toolchains u.xml -l a.log --log-file b.log verify": "mvn verify"}.items():
        got = machine.build_name(command.split())
        check(f"build_name({command!r}) is {name!r}", got == name, got)


def test_tmp_files(box: Box) -> None:
    box.jobs.parent.mkdir(parents=True, exist_ok=True)
    dead = subprocess.Popen(["true"])
    dead.wait()
    stale, live = (box.jobs.with_name(f"heavy.json.{pid}.tmp") for pid in (dead.pid, os.getppid()))
    for path in (stale, live):
        path.write_text("{", encoding="utf-8")
    with machine.locked_jobs():
        pass
    check("a locked write prunes a tmp file whose writer is dead, not a live one", not stale.exists() and live.exists(),
          sorted(p.name for p in box.jobs.parent.iterdir()))
    live.unlink()
    real = os.replace

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    machine.os.replace = full
    try:
        with machine.locked_jobs():
            pass
        raised = False
    except OSError:
        raised = True
    finally:
        machine.os.replace = real
    check("a write that fails before the rename raises and leaves no tmp file",
          raised and not list(box.jobs.parent.glob("*.tmp")), sorted(p.name for p in box.jobs.parent.iterdir()))


def wait_for(condition, timeout: float = 15) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


def test_concurrency(box: Box) -> None:
    box.mem(30, 20)  # one 14G gradle job fits above all-in's 3G; a second does not
    box.jobs.parent.mkdir(parents=True, exist_ok=True)
    # Hold the lock while both start, so both reach it before either is admitted.
    with box.jobs.with_name("heavy.json.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        procs = [box.popen("heavy", "--kind", "gradle", "--no-wait", "--", "sleep", "3") for _ in range(2)]
        time.sleep(1.5)
        fcntl.flock(held, fcntl.LOCK_UN)
    results = [(proc.wait(timeout=60), proc.stderr.read()) for proc in procs]
    codes = sorted(code for code, _ in results)
    check("two racing --no-wait calls: one admitted, one exits 75", codes == [0, 75], results)
    check("both reservations released", box.reservations() == {}, box.reservations())

    box.mem(30, 25)
    proc = box.popen("heavy", "--", "sleep", "60")
    check("a heavy job's reservation is recorded", wait_for(lambda: any(j.get("running") for j in box.reservations().values())),
          box.reservations())
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    check("a SIGKILLed job leaves its reservation", len(box.reservations()) == 1, box.reservations())
    result = box.cli("machine")
    check("the next call prunes it", "running   0" in result.stdout and box.reservations() == {}, result.stdout)

    me = os.getpid()
    box.jobs.write_text(json.dumps({"reused": {"pid": me, "start": "1", "size": GB, "kind": "default", "cmd": "x",
                                               "since": time.time(), "running": True}}), encoding="utf-8")
    box.cli("machine")
    check("a live pid with another start time is pruned (pid reuse)", box.reservations() == {}, box.reservations())

    proc = box.popen("heavy", "--", "sleep", "60")
    wait_for(lambda: bool(box.reservations()))
    proc.send_signal(signal.SIGTERM)
    code = proc.wait(timeout=30)
    check("SIGTERM stops the job and releases its reservation", code != 0 and box.reservations() == {},
          (code, box.reservations()))

    box.mem(30, 25)
    proc = box.popen("heavy", "--size", "18G", "--", "sleep", "60")
    wait_for(lambda: bool(box.reservations()))
    waiter = box.popen("heavy", "--size", "18G", "--", "true")
    check("a job that does not fit waits and is counted", wait_for(lambda: "waiting   1" in box.cli("machine").stdout))
    waiter.send_signal(signal.SIGINT)
    waiter.wait(timeout=30)
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait(timeout=30)
    check("SIGINT while waiting releases the waiting entry", box.reservations() == {}, box.reservations())

    inode = box.jobs.stat().st_ino
    box.cli("machine")
    check("heavy.json is replaced whole, never rewritten in place", box.jobs.stat().st_ino != inode
          and not list(box.jobs.parent.glob("*.tmp")), sorted(p.name for p in box.jobs.parent.iterdir()))

    # A terminal's Ctrl-C sends SIGINT to the whole foreground process group; the child must get it once.
    ready, count = box.jobs.parent / "ready", box.jobs.parent / "count"
    script = ("import signal, sys, time\nn = []\nsignal.signal(signal.SIGINT, lambda *_: n.append(1))\n"
              f"open({str(ready)!r}, 'w').close()\nend = time.time() + 10\n"
              "while not n and time.time() < end:\n    time.sleep(0.05)\ntime.sleep(1.5)\n"
              f"open({str(count)!r}, 'w').write(str(len(n)))\nsys.exit(5)\n")
    master, slave = os.openpty()  # heavy's controlling terminal, so the Ctrl-C below comes from a real one
    proc = subprocess.Popen([sys.executable, str(CLI), "heavy", "--", sys.executable, "-c", script], env=box.env,
                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
    os.close(slave)
    wait_for(ready.exists)
    os.write(master, b"\x03")
    code = proc.wait(timeout=30)
    os.close(master)
    got = count.read_text(encoding="utf-8") if count.exists() else None
    check("Ctrl-C on the terminal reaches the child once, and heavy exits with its code", code == 5 and got == "1",
          (code, got))
    check("and releases the reservation", box.reservations() == {}, box.reservations())

    # A SIGINT sent to heavy alone (`kill -INT`, a gate runner) must reach the build, or it keeps running.
    ready.unlink()
    count.unlink()
    proc = box.popen("heavy", "--", sys.executable, "-c", script)
    wait_for(ready.exists)
    proc.send_signal(signal.SIGINT)
    code = proc.wait(timeout=30)
    got = count.read_text(encoding="utf-8") if count.exists() else None
    check("a SIGINT to heavy alone is passed on to the child once", code == 5 and got == "1", (code, got))
    check("and releases the reservation too", box.reservations() == {}, box.reservations())


def test_exit(box: Box) -> None:
    box.mem(30, 25)
    result = box.cli("heavy", "--", sys.executable, "-c", "import sys; sys.exit(3)")
    check("heavy exits with the command's code (3)", result.returncode == 3, result.stderr)
    check("and leaves no reservation", box.reservations() == {}, box.reservations())
    result = box.cli("heavy", "--size", "40G", "--", "true", timeout=10)
    check("a size that can never fit exits 2 at once", result.returncode == 2 and "never" in result.stderr, result.stderr)
    box.cli("machine", "use", "quiet")
    result = box.cli("heavy", "--no-wait", "--", "true", timeout=10)
    check("quiet admits nothing: --no-wait exits 75", result.returncode == 75, (result.returncode, result.stderr))
    box.cli("machine", "use", "all-in")
    for args in (["heavy", "true"], ["heavy", "--size", "4G", "--kind", "cargo", "--", "true"],
                 ["heavy", "--size", "huge", "--", "true"], ["machine", "bogus"]):
        check(f"usage error exits 2: {' '.join(args)}", box.cli(*args).returncode == 2)
    probe = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "true"], capture_output=True, check=False) \
        if machine.shutil.which("systemd-run") else None
    if probe is None or probe.returncode != 0:
        print("skip the systemd scope check: systemd-run --user is unavailable here")
        return
    result = box.cli("heavy", "--", sys.executable, "-c", "print(open('/proc/self/cgroup').read())")
    unified = [line for line in result.stdout.splitlines() if line.startswith("0::")]
    own = [line for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines() if line.startswith("0::")]
    # This process may already sit in a desktop app-*.scope, so the child must be in a different cgroup, and in
    # the transient run-*.scope that systemd-run makes.
    check("the command runs in a systemd-run scope of its own", result.returncode == 0 and unified
          and unified != own and re.fullmatch(r"run-[^/]+\.scope", unified[0].rsplit("/", 1)[-1]) is not None,
          (own, result.stdout + result.stderr))


def body(work: Path) -> None:
    box = Box(work)
    test_profiles(box)
    test_admission(box)
    test_small_machine(box)
    test_heavy_kind()
    test_tmp_files(box)
    test_concurrency(box)
    test_exit(box)


sys.exit(run("machine-", body, lambda: (passed, failed)))
