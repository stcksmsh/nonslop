"""Checks the plugin manifest declares its Claude Code minimum and hosts, and that its version is the top CHANGELOG entry. Run: python3 tests/test_manifest.py"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
failures = []

top = re.search(r"^## (\d+\.\d+\.\d+)$", changelog, re.MULTILINE)
if not top or manifest.get("version") != top.group(1):
    failures.append(f"version {manifest.get('version')!r} is not the top CHANGELOG entry {top and top.group(1)!r}")

engine = manifest.get("engines", {}).get("claude-code", "")
minimum = re.fullmatch(r">=(\d+\.\d+\.\d+)", engine)
if not minimum:
    failures.append(f"engines.claude-code is {engine!r}, expected '>=X.Y.Z'")
elif tuple(map(int, minimum.group(1).split("."))) < (2, 1, 328):
    failures.append(f"engines.claude-code {engine!r} is below 2.1.328, the release that first names PostToolBatch")

if manifest.get("network", {}).get("hosts") != ["api.github.com"]:
    failures.append(f"network.hosts is {manifest.get('network', {}).get('hosts')!r}, expected ['api.github.com']")

for line in failures:
    print(f"FAIL  {line}")
if not failures:
    print("pass  manifest declares engines and network.hosts, version matches CHANGELOG")
sys.exit(1 if failures else 0)
