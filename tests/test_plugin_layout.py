"""Checks the marketplace installs only plugin/, and that plugin/ holds what a running plugin reads and none of
the repository's internals. Run: python3 tests/test_plugin_layout.py"""
import json
import re
import subprocess
import sys

from harness import PLUGIN, ROOT

failures = []

marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
sources = [p.get("source") for p in marketplace.get("plugins", [])]
if sources != ["./plugin"]:
    failures.append(f"marketplace.json plugin sources are {sources!r}, expected ['./plugin']")

listed = subprocess.run(["git", "ls-files", "--", "plugin"], cwd=ROOT, capture_output=True, text=True, check=False)
files = [line.removeprefix("plugin/") for line in listed.stdout.splitlines()]
if listed.returncode != 0 or not files:
    failures.append(f"`git ls-files plugin` listed nothing: {listed.stderr.strip()}")
internal = re.compile(r"^(eval/|tests/|tools/cloud/|docs/STATE\.md$|docs/history/)")
failures += [f"plugin/{f} is a repository internal and would be installed" for f in files if internal.match(f)]

for required in (".claude-plugin/plugin.json", "hooks/hooks.json", "cli/nonslop", "rules/core.md", "rules/roles.md", "templates/nonslop.toml",
                 "templates/nonslop.reference.toml",
                 "examples/kabl.nonslop.toml", "LICENSE-MIT", "LICENSE-APACHE", "THIRD_PARTY.md"):
    if required not in files:
        failures.append(f"plugin/{required} is missing")

for old in (".claude-plugin/plugin.json", "agents", "cli", "hooks", "rules", "scripts", "skills", "templates", "examples",
            "tools/slopstop"):
    if (ROOT / old).exists():
        failures.append(f"{old} is still at the repository root; it belongs under plugin/")

hooks_file = PLUGIN / "hooks" / "hooks.json"
hooks = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"] if hooks_file.is_file() else {}
for event, groups in hooks.items():
    for group in groups:
        for hook in group["hooks"]:
            script = re.match(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}"/(\S+)', hook["command"])
            if not script or not (PLUGIN / script.group(1)).is_file():
                failures.append(f"{event} hook `{hook['command']}` does not run a file under plugin/")

for line in failures:
    print(f"FAIL  {line}")
if not failures:
    print(f"pass  marketplace installs ./plugin: {len(files)} files, no repository internals, every hook script inside")
sys.exit(1 if failures else 0)
