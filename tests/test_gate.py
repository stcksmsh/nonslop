"""`nonslop gate` against fake /proc and sysfs trees: each threshold at its boundary, park, no battery,
a missing /proc failing closed, no power supplies counting as AC, and --wait passing after a recheck. Run: python3 tests/test_gate.py
"""
import contextlib
import importlib
import io
import os
import sys
from collections import namedtuple
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
gate = importlib.import_module("gate")

Usage = namedtuple("Usage", "total used free")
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


class Machine:
    """A fake /proc and /sys; load and free disk are patched in by `apply`."""

    def __init__(self, work: Path) -> None:
        self.proc, self.sys = work / "proc", work / "sys"
        self.proc.mkdir(parents=True)
        self.load, self.disk_gb = 1.0, 100
        self.mem_kb(16 * 1024 * 1024)
        self.supplies = self.sys / "class" / "power_supply"
        self.supplies.mkdir(parents=True)

    def mem_kb(self, kb: int) -> None:
        (self.proc / "meminfo").write_text(f"MemTotal: 33554432 kB\nMemAvailable: {kb} kB\n", encoding="utf-8")

    def supply(self, name: str, kind: str, **files: str) -> None:
        path = self.supplies / name
        path.mkdir(exist_ok=True)
        (path / "type").write_text(kind + "\n", encoding="utf-8")
        for key, value in files.items():
            (path / key).write_text(value + "\n", encoding="utf-8")

    def gate(self, *args: str) -> tuple[int, str]:
        gate.PROC, gate.SYS = self.proc, self.sys
        os.getloadavg = lambda: (self.load, 0.0, 0.0)
        gate.shutil.disk_usage = lambda _path: Usage(0, 0, self.disk_gb * GB)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = gate.cmd_gate(list(args))
        return code, out.getvalue()


def body(work: Path) -> None:
    real_load, real_usage, real_sleep = os.getloadavg, gate.shutil.disk_usage, gate.time.sleep
    try:
        cases(work)
    finally:
        os.getloadavg, gate.shutil.disk_usage, gate.time.sleep = real_load, real_usage, real_sleep


def cases(work: Path) -> None:
    box = Machine(work / "a")
    box.supply("AC", "Mains", online="1")
    box.supply("BAT0", "Battery", capacity="80")
    code, out = box.gate()
    check("all pass exits 0", code == 0, out)
    check("one line per check with value and threshold", len(out.splitlines()) == 4
          and "MemAvailable 16.0 GB (need >= 8 GB)" in out and "1-min load 1.00 (need < 16)" in out
          and "100.0 GB free" in out and "need >= 10 GB" in out, out)

    box.mem_kb(8 * 1024 * 1024)
    check("memory exactly 8 GB passes", box.gate()[0] == 0)
    box.mem_kb(8 * 1024 * 1024 - 1)
    code, out = box.gate()
    check("memory just under 8 GB fails", code == 1 and "memory  FAIL" in out, out)
    box.mem_kb(16 * 1024 * 1024)

    box.load = 15.99
    check("load 15.99 passes", box.gate()[0] == 0)
    box.load = 16.0
    code, out = box.gate()
    check("load 16 fails", code == 1 and "load    FAIL  1-min load 16.00 (need < 16)" in out, out)
    box.load = 1.0

    box.disk_gb = 10
    check("disk exactly 10 GB passes", box.gate()[0] == 0)
    box.disk_gb = 9.99
    code, out = box.gate("--path", str(work))
    check("disk under 10 GB fails, on --path", code == 1 and "disk    FAIL" in out and f"free on {work} " in out, out)
    box.disk_gb = 100

    box.supply("AC", "Mains", online="0")
    box.supply("BAT0", "Battery", capacity="40")
    code, out = box.gate()
    check("battery exactly 40% off AC passes", code == 0 and "on battery 40%" in out, out)
    box.supply("BAT0", "Battery", capacity="39")
    code, out = box.gate()
    check("battery 39% off AC fails, no park", code == 1 and "PARK" not in out and "power   FAIL" in out, out)
    box.supply("BAT0", "Battery", capacity="20")
    check("battery exactly 20% is not a park", box.gate()[0] == 1)
    box.supply("BAT0", "Battery", capacity="19")
    code, out = box.gate()
    check("battery 19% off AC parks", code == 2 and "PARK" in out, out)
    check("the park line advises, it does not tell anything to stop",
          "start no heavy job until on AC" in out and "stop what can stop" not in out, out)
    code, out = box.gate("--wait", "--interval", "1")
    check("--wait exits 2 at once on park", code == 2 and out.count("PARK") == 1, out)
    box.supply("USBC", "USB", online="1")
    code, out = box.gate()
    check("USB power online counts as AC, even at 19%", code == 0 and "on AC, battery 19%" in out, out)

    bare = Machine(work / "b")
    bare.supply("AC", "Mains", online="0")
    code, out = bare.gate()
    check("no battery counts as on AC", code == 0 and "power   ok    on AC" in out, out)

    missing = Machine(work / "c")
    (missing.proc / "meminfo").unlink()
    missing.supplies.rmdir()
    code, out = missing.gate()
    check("missing /proc/meminfo fails closed; no power_supply directory (a container) counts as on AC", code == 1
          and "meminfo unreadable" in out and "power   ok    on AC" in out and "power_supply missing" not in out, out)

    waiting = Machine(work / "d")
    waiting.load = 20.0
    sleeps = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        waiting.load = 2.0

    gate.time.sleep = sleep
    code, out = waiting.gate("--wait", "--interval", "5")
    check("--wait rechecks after the interval and passes", code == 0 and sleeps == [5.0]
          and "load    FAIL" in out and "load    ok" in out and "waiting 5s" in out, out)
    waiting.load = 20.0
    code, out = waiting.gate()
    check("without --wait a failure exits 1 at once", code == 1 and len(sleeps) == 1, out)

    for bad in (["--interval"], ["--interval", "0"], ["--interval", "nan"], ["--interval", "inf"], ["--bogus"]):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                waiting.gate(*bad)
            check(f"usage error {bad}", False, "no exit")
        except SystemExit as stop:
            # 64, not 2: 2 already means park.
            check(f"usage error {bad}", stop.code == 64 and "usage" in err.getvalue(), (stop.code, err.getvalue()))

    real_platform = sys.platform
    try:
        for other in ("darwin", "win32"):
            sys.platform = other
            waiting.load = 99.0  # would fail every threshold on Linux
            code, out = waiting.gate("--wait")
            check(f"{other}: Linux-only line, exit 0, nothing checked", code == 0
                  and out == "gate: Linux only, not limiting\n", (code, out))
            direct = io.StringIO()
            with contextlib.redirect_stdout(direct):
                code = gate.evaluate(work)  # what dispatch calls
            check(f"{other}: evaluate passes", code == 0 and "Linux only" in direct.getvalue(), (code, direct.getvalue()))
    finally:
        sys.platform = real_platform


def totals() -> tuple[int, int]:
    return passed, failed


sys.exit(run("gate-", body, totals))
