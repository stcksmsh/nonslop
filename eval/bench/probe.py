#!/usr/bin/env python3
"""Check inside the benchmark image that each setup really loads. No model is called.

Runs two sessions per arm on one workspace, as two checkpoints do, against stub.py.
Exits 1 when a plugin, one of its hooks or the carried-over state is missing.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import run
from stub import Stub

# Text of each plugin's rules at session start: a hook can run and still load nothing.
RULES = {"nonslop": "# nonslop", "rules-only": "# nonslop", "style-only": "**Style**",
         "ponytail": "PONYTAIL MODE ACTIVE", "caveman": "CAVEMAN MODE ACTIVE"}
# The hooks each plugin must be seen to run.
EVENTS = {"nonslop": {"SessionStart", "PreToolUse", "Stop"},
          "rules-only": {"SessionStart"}, "style-only": {"SessionStart"},
          "ponytail": {"SessionStart"}, "caveman": {"SessionStart"}}


def session(image, arm, workspace, url, without_plugins):
    command = [
        "docker", "run", "--rm", "--network", "host",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{workspace}:/workspace", "-w", "/workspace",
        "-e", "HOME=/tmp/agent_home", "-e", "ANTHROPIC_API_KEY=stub-not-a-key",
        "-e", f"ANTHROPIC_BASE_URL={url}",
        "-e", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
    ]
    if without_plugins:
        command += ["--tmpfs", "/opt/plugins"]
    command += [
        image, "/opt/setup/claude-arm", arm, "--output-format", "stream-json", "--verbose",
        "--include-hook-events", "--permission-mode", "bypassPermissions",
        "--model", "claude-sonnet-5-6", "--print", "--", "Create main.py.",
    ]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600)
    events = []
    for line in done.stdout.splitlines():
        if line.startswith("{"):
            events.append(json.loads(line))
    return done.returncode, events, done.stderr.strip()


def probe(image, arm, work, commit, without_plugins):
    """Return what is missing for one arm, printing the evidence on the way."""
    workspace = work / "probe" / arm
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    missing = []
    for number in (1, 2):
        with Stub("main", commit=commit) as stub:
            code, events, stderr = session(image, arm, workspace, stub.url, without_plugins)
        init = next((e for e in events if e.get("subtype") == "init"), {})
        # Claude Code lists its own built-in plugins too, all named cc-plugin-*.
        loaded = [p["name"] for p in init.get("plugins", []) if not p["name"].startswith("cc-plugin-")]
        hooks = [e for e in events if e.get("subtype") == "hook_response"]
        seen = sorted({e["hook_event"] for e in hooks})
        result = next((e for e in events if e.get("type") == "result"), {})
        print(f"{arm} session {number}: exit {code}, plugins {loaded}, hooks {seen}, "
              f"turns {result.get('num_turns')}")
        for hook in hooks:
            text = " ".join((hook.get("output") or "").split())
            if hook["hook_event"] in EVENTS.get(arm, ()) and text:
                print(f"  {hook['hook_event']} exit {hook.get('exit_code')}: {text[:200]}")
        if code != 0 or not result:
            missing.append(f"{arm} session {number}: did not finish: {stderr[-300:]}")
        if arm in EVENTS:
            starts = [hook.get("output") or "" for hook in hooks if hook["hook_event"] == "SessionStart"]
            if not any(RULES[arm] in output for output in starts):
                missing.append(f"{arm} session {number}: its rules were not loaded")
            # The rules-only arm is a cut-down copy that keeps the plugin's name.
            if ("nonslop" if arm == "rules-only" else arm) not in loaded:
                missing.append(f"{arm} session {number}: plugin not loaded")
            for event in sorted(EVENTS[arm] - set(seen)):
                missing.append(f"{arm} session {number}: no {event} hook ran")
            # Full rules hold the Style heading too, so the text must start with it and come once.
            if arm == "style-only" and [o.startswith(RULES[arm]) for o in starts] not in ([], [True]):
                missing.append(f"{arm} session {number}: another SessionStart hook ran")
            if arm in ("rules-only", "style-only"):
                for event in sorted(set(seen) - EVENTS[arm]):
                    missing.append(f"{arm} session {number}: a {event} hook ran")
        elif loaded:
            missing.append(f"{arm}: unexpected plugins {loaded}")
    if arm in ("nonslop", "rules-only") and not missing:
        log = subprocess.run(["git", "log", "--oneline", "--all"], cwd=workspace,
                             capture_output=True, text=True).stdout.strip()
        print("  history after session 2:", "; ".join(log.splitlines()))
        if not (workspace / ".nonslop.toml").is_file() or "Add project wiring" not in log:
            missing.append(f"{arm}: the second checkpoint lost the history or .nonslop.toml")
    if arm == "md-handover" and not (workspace / "HANDOVER.md").is_file():
        missing.append("md-handover: no HANDOVER.md")
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=run.REPO / ".claude" / "tmp" / "bench")
    parser.add_argument("--arms", default=",".join(run.ARMS))
    parser.add_argument("--without-plugins", action="store_true",
                        help="hide the plugins, to see that this check then fails")
    parser.add_argument("--leave-dirty", action="store_true",
                        help="the canned agent commits nothing, so a finish hook may block")
    args = parser.parse_args(argv)
    image = run.agent_image(run.load_arm("plain")["agent"]["version"])
    missing = []
    for arm in args.arms.split(","):
        missing += probe(image, arm, args.work.resolve(), not args.leave_dirty,
                         args.without_plugins)
    if missing:
        sys.exit("\n".join(missing))
    print("ok: every setup loaded")


if __name__ == "__main__":
    main()
