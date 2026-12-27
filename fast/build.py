#!/usr/bin/env python3
"""Builds the fast hook program for a release: `python3 fast/build.py [folder]`.

Six files, one for each system, go to the folder (default .claude/tmp/fast); upload them as assets of the release.
Their checksums go to plugin/scripts/fast.sums, which is committed with the version bump, because
fast_install.py accepts no download that is not listed there. The same Go version makes the same bytes on every machine.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent / "plugin"
SYSTEMS = [(system, chip) for system in ("linux", "darwin", "windows") for chip in ("amd64", "arm64")]


def build(target: Path, version: str, system: str = "", chip: str = "") -> None:
    """One program; without a system, for the machine this runs on."""
    env = {**os.environ, "CGO_ENABLED": "0", "GOFLAGS": "", **({"GOOS": system, "GOARCH": chip} if system else {})}
    subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-ldflags", f"-s -w -X main.version={version}",
                    "-o", str(target), "."], cwd=HERE, env=env, check=True)


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else HERE.parent / ".claude" / "tmp" / "fast").resolve()
    out.mkdir(parents=True, exist_ok=True)
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    sums = ""
    for system, chip in SYSTEMS:
        name = f"nonslop-hook-{version}-{system}-{chip}{'.exe' if system == 'windows' else ''}"
        build(out / name, version, system, chip)
        sums += f"{hashlib.sha256((out / name).read_bytes()).hexdigest()}  {name}\n"
    (PLUGIN / "scripts" / "fast.sums").write_text(sums, encoding="utf-8")
    print(f"{sums}\nin {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
