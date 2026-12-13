"""`nonslop gate`: may this machine start a heavy job now?

  nonslop gate [--wait] [--interval SECONDS] [--path DIR]

Checks free memory, load, power and free disk, one line each. Exit 0 when all pass, 1 when one
fails, 2 to park: on battery below PARK_BATTERY_PCT, where no heavy job should start until on AC;
64 on a usage error.
--wait rechecks every --interval seconds (default 60) until all pass; a park ends it at once.
Linux only: a missing /proc or sysfs entry fails its check instead of passing it.
"""

import math
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path

from nonslop_config import usage_error

GB = 1024 ** 3
MIN_MEM_GB = 8
MAX_LOAD_1M = 16
MIN_BATTERY_PCT = 40
PARK_BATTERY_PCT = 20
MIN_DISK_GB = 10
AC_TYPES = ("Mains", "USB")

# Module-level so the tests can point them at fake trees; the command has no flag for them.
PROC = Path("/proc")
SYS = Path("/sys")
USAGE = "usage: nonslop gate [--wait] [--interval SECONDS] [--path DIR]"


def read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def check_mem() -> tuple[bool, str]:
    text = read(PROC / "meminfo")
    if text is None:
        return False, f"memory  FAIL  {PROC / 'meminfo'} unreadable (need MemAvailable >= {MIN_MEM_GB} GB)"
    for line in text.splitlines():
        fields = line.split()
        if fields[:1] == ["MemAvailable:"] and len(fields) >= 2 and fields[1].isdigit():
            available = int(fields[1]) * 1024 / GB
            ok = available >= MIN_MEM_GB
            return ok, f"memory  {'ok  ' if ok else 'FAIL'}  MemAvailable {available:.1f} GB (need >= {MIN_MEM_GB} GB)"
    return False, f"memory  FAIL  no MemAvailable in {PROC / 'meminfo'} (need >= {MIN_MEM_GB} GB)"


def check_load() -> tuple[bool, str]:
    try:
        load = os.getloadavg()[0]
    except OSError:
        return False, f"load    FAIL  load average unavailable (need 1-min < {MAX_LOAD_1M})"
    ok = load < MAX_LOAD_1M
    return ok, f"load    {'ok  ' if ok else 'FAIL'}  1-min load {load:.2f} (need < {MAX_LOAD_1M})"


def power_state() -> tuple[bool, int | None, str | None]:
    """(on AC, lowest battery %, error). A machine with no battery is on AC."""
    base = SYS / "class" / "power_supply"
    if not base.is_dir():  # containers and cloud VMs have no power supplies to list, and no battery
        return True, None, None
    on_ac, capacities = False, []
    for supply in sorted(base.iterdir()):
        kind = read(supply / "type")
        if kind in AC_TYPES and read(supply / "online") == "1":
            on_ac = True
        elif kind == "Battery":
            capacity = read(supply / "capacity")
            if capacity is None or not capacity.isdigit():
                return on_ac, None, f"{supply / 'capacity'} unreadable"
            capacities.append(int(capacity))
    if not capacities:
        return True, None, None
    return on_ac, min(capacities), None


def check_power(on_ac: bool, battery: int | None, error: str | None) -> tuple[bool, str]:
    need = f"(need AC or battery >= {MIN_BATTERY_PCT}%)"
    if on_ac:
        return True, "power   ok    on AC" if battery is None else f"power   ok    on AC, battery {battery}%"
    if error:
        return False, f"power   FAIL  {error} {need}"
    ok = battery >= MIN_BATTERY_PCT
    return ok, f"power   {'ok  ' if ok else 'FAIL'}  on battery {battery}% {need}"


def check_disk(path: Path) -> tuple[bool, str]:
    try:
        free = shutil.disk_usage(path).free / GB
    except OSError as error:
        return False, f"disk    FAIL  {path}: {error.strerror} (need >= {MIN_DISK_GB} GB free)"
    ok = free >= MIN_DISK_GB
    return ok, f"disk    {'ok  ' if ok else 'FAIL'}  {free:.1f} GB free on {path} (need >= {MIN_DISK_GB} GB)"


def evaluate(path: Path) -> int:
    """Prints one line per check; returns the exit code (0 pass, 1 fail, 2 park)."""
    if not sys.platform.startswith("linux"):
        print("gate: Linux only, not limiting")  # exit 1 here would make --wait spin forever and dispatch never claim
        return 0
    on_ac, battery, error = power_state()
    results = [check_mem(), check_load(), check_power(on_ac, battery, error), check_disk(path)]
    for _, line in results:
        print(line)
    if not on_ac and battery is not None and battery < PARK_BATTERY_PCT:
        print(f"PARK    on battery {battery}% (below {PARK_BATTERY_PCT}%): start no heavy job until on AC")
        return 2
    return 0 if all(ok for ok, _ in results) else 1


def cmd_gate(args: list[str]) -> int:
    wait, interval, path = False, 60.0, Path.cwd()
    rest = list(args)
    try:
        while rest:
            arg = rest.pop(0)
            if arg == "--wait":
                wait = True
            elif arg == "--interval":
                interval = float(rest.pop(0))
                if not math.isfinite(interval) or interval <= 0:
                    raise ValueError
            elif arg == "--path":
                path = Path(rest.pop(0))
            else:
                raise ValueError
    except (IndexError, ValueError):
        usage_error(USAGE, 64)  # 2 already means park
    return wait_until_clear(path, interval) if wait else evaluate(path)


def wait_until_clear(path: Path, interval: float, timeout: float | None = None,
                     say: Callable[[str], None] = lambda line: print(line, flush=True)) -> int:
    """Evaluate every `interval` seconds until the gate passes, parks, or `timeout` seconds (None: never)
    pass; returns the last evaluate code. `say` gets the line printed before each wait."""
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        code = evaluate(path)
        if code != 1 or (deadline is not None and time.monotonic() + interval > deadline):
            return code
        say(f"gate    waiting {interval:g}s before the next check")
        time.sleep(interval)
