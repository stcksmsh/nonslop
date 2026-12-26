"""SessionStart always gets the rules into the context: capped, before any git call, with an unwritable
scratch dir, a hanging git or odd input, and without touching a parent session's files from a subagent.

Builds a throwaway wired repository and feeds the hook the JSON Claude Code would send. No network.
Run: python3 tests/test_session_start.py
"""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, run

SCRIPT = PLUGIN / "scripts" / "session_start.py"
CORE = (PLUGIN / "rules" / "core.md").read_text(encoding="utf-8")
ROLES = (PLUGIN / "rules" / "roles.md").read_text(encoding="utf-8")
MAIN_MAX_BYTES = 5300  # what a main session's start may cost in a freshly wired project
# The same for a subagent's text without its scratch path. Claude Code shows only a preview of hook output
# above 10,000 characters, and a project's own commands and notes need the rest.
SUBAGENT_MAX_CHARS = 7924
SOLO = "- Do the owner's task yourself."
CONFIG = '[state]\nfile = "docs/STATE.md"\n\n[env]\nscratch = ".claude/tmp"\n'
MAX_BYTES = 9000  # session_start.MAX_BYTES
HOOK_TIMEOUT_S = 10  # hooks.json gives SessionStart and the --late hooks ten seconds
results: list[bool] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    results.append(condition)
    print(f"ok   {name}" if condition else f"FAIL {name} {str(detail)[:400]}")


def hook(payload: object, *args: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                          check=False, env=env, cwd=cwd, timeout=30)


def make_repo(work: Path, name: str, state: str) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "STATE.md").write_text(state, encoding="utf-8")
    return repo


def has_rules(out: str) -> bool:
    return out.startswith("# nonslop\n" + CORE)


def start_text(cwd: Path, session: str = "s", source: str = "startup") -> str:
    return hook({"cwd": str(cwd), "session_id": session, "source": source}).stdout


def subagent_text(cwd: Path) -> str:
    out = hook({"cwd": str(cwd), "agent_id": "a1"}, "--subagent").stdout
    return json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_main_rules(work: Path) -> None:
    """A main session gets the rules for doing the owner's task; the rest is in `nonslop rules`."""
    repo = make_repo(work, "fresh", "")
    (repo / "docs" / "STATE.md").unlink()
    template = (PLUGIN / "templates" / "nonslop.toml").read_text(encoding="utf-8")
    (repo / ".nonslop.toml").write_text(template, encoding="utf-8")
    out = start_text(repo)
    check(f"lean: a fresh project's start is within {MAIN_MAX_BYTES} bytes",
          has_rules(out) and len(out.encode()) <= MAIN_MAX_BYTES, len(out.encode()))
    check("lean: it says who needs the full rules and how to get them",
          "Coordinating, building or reviewing slices needs the full rules: run `nonslop rules`." in out, out[-600:])
    check("lean: it says there is no need to open the config", "No need to open `.nonslop.toml`" in out, out[-600:])
    check("lean: no BLOCKED report format, no roles", "`tried:`" not in out and "**Roles**" not in out, out)
    late = hook({"cwd": str(repo), "session_id": "late", "hook_event_name": "UserPromptSubmit"}, "--late").stdout
    late = json.loads(late)["hookSpecificOutput"]["additionalContext"]
    check("lean: a late start prints the same text", late.strip() == out.strip(), late[-600:])
    full = {"--subagent": subagent_text(repo), "nonslop rules": hook({}, "--print", cwd=repo).stdout}
    for name, text in full.items():
        check(f"full: {name} has both rule files", has_rules(text) and ROLES in text, text[:200])
        for rule in ("Merge policy: the coordinator merges after verify passes", "Subagents never merge.",
                     "Never stack pull requests.", "One writer per worktree.",
                     "Never print build logs, lockfiles or binary listings",
                     'A slice is its numbered "Done means" items and its `Scope In` paths, nothing more.',
                     "If an item cannot be met in full, report `BLOCKED`.",
                     "A builder's `BLOCKED` report carries `tried:`"):
            check(f"full: {name} says: {rule[:40]}", rule in text)
    bare = json.loads(hook({"cwd": str(repo)}, "--subagent").stdout)["hookSpecificOutput"]["additionalContext"]
    check(f"full: a fresh project's subagent text is within {SUBAGENT_MAX_CHARS} characters",
          ROLES in bare and len(bare) <= SUBAGENT_MAX_CHARS, len(bare))
    for name, text in {"main session": out, **full}.items():
        for rule in ("Never deliver less than was asked and call it done:", "ask instead of guessing.",
                     "Branch from `origin/<default>` after `git fetch`", "(tests, builds, scripts)"):
            check(f"{name} says: {rule}", rule in text)
    accept = "accept an input with one obvious meaning even if the spec does not list it, unless the spec says to reject it"
    for name, text in {"main session": out, **full}.items():
        check(f"{name}: least code is not least input", accept in text and "Never at a trust boundary." in text)
        check(f"{name}: test, add, commit and push go in one call",
              "chain the last test run, `git add <files>`, commit and push with `&&` in one call." in text
              and "Do not look at git again after it succeeded." in text and "Otherwise prefer plain commands" in text)
    (repo / ".nonslop.toml").write_text('[commands]\ntest = "make check"\n[rules]\nnotes = ["Ask Ana first."]\n',
                                        encoding="utf-8")
    out = start_text(repo)
    check("lean: the project's commands and notes are shown", "- test: `make check`" in out and "- Ask Ana first." in out,
          out[-600:])


def test_main_scratch(work: Path) -> None:
    """The main session's scratch is one path, right from where the session runs, and claimed only when made."""
    repo = make_repo(work, "scratch", "# State\n")
    exists = "`{}/` already exists"
    check("scratch: the default path", exists.format(".claude/tmp/main") in start_text(repo)
          and (repo / ".claude/tmp/main").is_dir())
    absolute = exists.format(repo.resolve() / ".claude/tmp/main")
    check("scratch: absolute from a subdirectory", absolute in start_text(repo / "docs"))
    subprocess.run(["git", "-C", str(repo), "add", ".nonslop.toml"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base"],
                   check=True)
    tree = work / "scratch-tree"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "side", str(tree)], check=True)
    out = start_text(tree)
    check("scratch: the main checkout's from a linked worktree", absolute in out and not (tree / ".claude/tmp/main").exists(),
          out[-400:])
    custom = make_repo(work, "custom", "# State\n")
    (custom / ".nonslop.toml").write_text('[env]\nscratch = "var/scratch"\n', encoding="utf-8")
    out = start_text(custom)
    check("scratch: a custom one is named", exists.format("var/scratch/main") in out and ".claude/tmp" not in out
          and (custom / "var/scratch/main").is_dir(), out[-400:])
    blocked = make_repo(work, "no-scratch", "# State\n")
    (blocked / ".claude").write_text("", encoding="utf-8")
    out = start_text(blocked)
    check("scratch: one that cannot be made is a warning, not a claim",
          "Could not prepare the scratch directory: [Errno" in out
          and "It belongs at `.claude/tmp/main/` in the main checkout." in out and "already exists" not in out, out[-400:])


def test_cap(work: Path) -> None:
    lines = [f"- line {n}: " + "a decision with its reason, kept for the next session to read " * 2
             for n in range(80)]
    repo = make_repo(work, "capped", "# State\n" + "\n".join(lines) + "\n")
    for source in ("startup", "clear"):
        result = hook({"cwd": str(repo), "session_id": "c1", "source": source})
        out = result.stdout
        check(f"H1 {source}: exits 0", result.returncode == 0, result.stderr)
        check(f"H1 {source}: core rules printed", has_rules(out), out[:200])
        check(f"H1 {source}: output within {MAX_BYTES} bytes", len(out.encode()) <= MAX_BYTES, len(out.encode()))
        check(f"H1 {source}: the state's path is printed", str(repo / "docs" / "STATE.md") in out, out[-300:])
        check(f"H1 {source}: none of the state's lines are printed", "- line " not in out, out[-300:])
    small = make_repo(work, "small", "# State\n## Next\nShip it.\n")
    out = hook({"cwd": str(small), "session_id": "c2", "source": "startup"}).stdout
    check("H1: a state under the cap is printed whole", "## Next\nShip it.\n" in out and "cut to fit" not in out,
          out[-300:])


def test_print_small(work: Path) -> None:
    """The Bash tool shows only a preview of long output, so the full rules come without the state."""
    repo = make_repo(work, "print", "# State\n" + "- a state line\n" * 4000)
    records = repo / ".claude" / "tmp" / "nonslop" / "slices"
    records.mkdir(parents=True)
    (records / "claude_x.json").write_text(json.dumps({"branch": "claude/x", "status": "open"}), encoding="utf-8")
    out = hook({}, "--print", cwd=repo).stdout
    state = repo / "docs" / "STATE.md"
    check("print: a 60 KB state file leaves the output within 12,000 bytes",
          state.stat().st_size >= 60_000 and len(out.encode()) <= 12_000, len(out.encode()))
    check("print: both rule files", has_rules(out) and ROLES in out, out[:200])
    check("print: no state and no slices", "- a state line" not in out and "claude/x" not in out, out[-400:])
    last = out.rstrip("\n").splitlines()[-1]
    check("print: the last line says where they are", str(state) in last and "`nonslop status`" in last, last)


def test_cap_edge(work: Path) -> None:
    """A state near the limit, with open slices after it, is printed whole or as its path, never cut."""
    repo = make_repo(work, "edge", "# State\n")
    records = repo / ".claude" / "tmp" / "nonslop" / "slices"
    records.mkdir(parents=True)
    for n in range(3):
        record = {"branch": f"claude/edge-{n}", "status": "open", "scope_in": [], "done": []}
        (records / f"claude_edge_{n}.json").write_text(json.dumps(record), encoding="utf-8")
    sent = {"cwd": str(repo), "session_id": "e1", "source": "startup"}
    room = MAX_BYTES - len(hook(sent).stdout.split("## Current state")[0].encode())
    state = repo / "docs" / "STATE.md"
    seen, broken = set(), []
    for size in range(room - 200, room + 20, 7):
        body = "x" * (size - 60) + "\nlast line\n"
        state.write_text("# State\n" + body, encoding="utf-8")
        out = hook(sent).stdout
        whole = body in out
        path_only = f"Too long to print here: read `{state}`." in out and "xxxx" not in out
        seen.add((whole, path_only))
        if not (whole or path_only) or len(out.encode()) > MAX_BYTES:
            broken.append(size)
    check("H1: a state around the limit is whole or a path, with slices after it",
          not broken and seen == {(True, False), (False, True)}, (room, broken, seen))


def test_cap_many_slices(work: Path) -> None:
    repo = make_repo(work, "slices", "# State\n## Next\nShip it.\n")
    records = repo / ".claude" / "tmp" / "nonslop" / "slices"
    records.mkdir(parents=True)
    for n in range(80):
        record = {"branch": f"claude/slice-with-a-long-name-{n}", "status": "open", "scope_in": [], "done": []}
        (records / f"claude_slice_{n}.json").write_text(json.dumps(record), encoding="utf-8")
    for source in ("startup", "clear"):
        out = hook({"cwd": str(repo), "session_id": "m1", "source": source}).stdout
        check(f"H1 80 slices {source}: core rules printed", has_rules(out), out[:200])
        check(f"H1 80 slices {source}: output within {MAX_BYTES} bytes", len(out.encode()) <= MAX_BYTES,
              len(out.encode()))
        last = out.rstrip("\n").splitlines()[-1]
        check(f"H1 80 slices {source}: ends with the cut note", "cut to fit" in last and "nonslop status" in last
              and "docs/STATE.md" in last, last)
    (repo / "docs" / "STATE.md").write_text("# State\n" + "- line of an oversized state\n" * 90, encoding="utf-8")
    for source in ("startup", "clear"):
        out = hook({"cwd": str(repo), "session_id": "m2", "source": source}).stdout
        check(f"H1 80 slices, oversized state, {source}: within {MAX_BYTES} bytes and the path printed",
              len(out.encode()) <= MAX_BYTES and str(repo / "docs" / "STATE.md") in out and "- line of" not in out,
              (len(out.encode()), out[-300:]))


def test_unwritable_scratch(work: Path) -> None:
    repo = make_repo(work, "readonly", "# State\n## Next\nShip it.\n")
    scratch = repo / ".claude" / "tmp"
    scratch.mkdir(parents=True)
    scratch.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(scratch, os.W_OK):  # root ignores the mode: nothing to test here
            check("H5: skipped, scratch stays writable for this user", True)
            return
        for source in ("startup", "compact", "clear"):
            result = hook({"cwd": str(repo), "session_id": "r1", "source": source})
            check(f"H5 {source}: exits 0 without a traceback", result.returncode == 0 and not result.stderr,
                  result.stderr[-400:])
            check(f"H5 {source}: rules printed", has_rules(result.stdout), result.stdout[:200])
        result = hook({"cwd": str(repo), "session_id": "r1", "hook_event_name": "PostToolUse"}, "--late")
        check("H5 --late: exits 0 without a traceback", result.returncode == 0 and not result.stderr,
              result.stderr[-400:])
    finally:
        scratch.chmod(stat.S_IRWXU)


def test_scratch_blocked_by_file(work: Path) -> None:
    """A regular file where the scratch dir's parent should be: mkdir fails for every user, root included."""
    repo = make_repo(work, "blocked", "# State\n## Next\nShip it.\n")
    (repo / ".claude").write_text("", encoding="utf-8")
    runs = {source: hook({"cwd": str(repo), "session_id": "b1", "source": source})
            for source in ("startup", "compact", "clear")}
    runs["--late"] = hook({"cwd": str(repo), "session_id": "b1", "hook_event_name": "PostToolUse"}, "--late")
    for name, result in runs.items():
        check(f"H5 file in the way, {name}: exit 0, no traceback", result.returncode == 0 and not result.stderr,
              result.stderr[-400:])
        if name != "--late":
            check(f"H5 file in the way, {name}: rules printed", has_rules(result.stdout), result.stdout[:200])


def test_hanging_git(work: Path) -> None:
    repo = make_repo(work, "slowgit", "# State\n## Next\nShip it.\n")
    fake = work / "fakebin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nexec sleep 20\n", encoding="utf-8")
    (fake / "git").chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ.get('PATH', '')}"}
    payload = json.dumps({"cwd": str(repo), "session_id": "g1", "source": "startup"})

    # Killed while git hangs: what reached stdout by then is what the session gets.
    proc = subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env)
    proc.stdin.write(payload)
    proc.stdin.close()
    time.sleep(2)
    proc.kill()
    early = proc.stdout.read()
    proc.wait()
    check("H6: rules printed before the first git call", has_rules(early), early[:200])

    began = time.monotonic()
    try:
        result = hook(payload, env=env)
        elapsed = time.monotonic() - began
        check("H6: exits 0 with the rules", result.returncode == 0 and has_rules(result.stdout), result.stderr[-400:])
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - began
    check(f"H6: finishes within the {HOOK_TIMEOUT_S} s hook timeout", elapsed < HOOK_TIMEOUT_S, f"{elapsed:.1f} s")

    late = {"cwd": str(repo), "session_id": "g2", "hook_event_name": "PostToolUse"}
    began = time.monotonic()
    first = hook(late, "--late", env=env)
    elapsed = time.monotonic() - began
    check(f"H6 --late: finishes within the {HOOK_TIMEOUT_S} s hook timeout", elapsed < HOOK_TIMEOUT_S,
          f"{elapsed:.1f} s")
    context = json.loads(first.stdout)["hookSpecificOutput"]["additionalContext"] if first.stdout else ""
    check("H6 --late: rules printed", has_rules(context), first.stderr[-400:])
    check("H6 --late: once per session", hook(late, "--late", env=env).stdout == "")


def test_subagent_compaction(work: Path) -> None:
    repo = make_repo(work, "subagent", "# State\n## Next\nShip it.\n")
    sessions = repo / ".claude" / "tmp" / "nonslop" / "sessions"
    sessions.mkdir(parents=True)
    markers = [sessions / f"p1{suffix}" for suffix in (".context", ".late", ".sent")]
    for marker in markers:
        marker.write_text("1", encoding="utf-8")
    # A merged slice's worktree left behind: the coordinator's start shows a Disk line for it.
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "claude/done",
                    str(repo / ".claude" / "worktrees" / "done")], check=True)
    (repo / ".claude" / "tmp" / "nonslop" / "slices").mkdir()
    (repo / ".claude" / "tmp" / "nonslop" / "slices" / "claude_done.json").write_text(
        json.dumps({"branch": "claude/done", "status": "merged"}), encoding="utf-8")
    out = hook({"cwd": str(repo), "session_id": "own", "source": "startup"}).stdout
    check("H7: the coordinator's own start shows the Disk line", "Disk: 1 finished worktree" in out, out[-300:])
    result = hook({"cwd": str(repo), "session_id": "p1", "source": "compact", "agent_id": "a1"})
    check("H7: exits 0 with the rules", result.returncode == 0 and has_rules(result.stdout), result.stderr[-400:])
    missing = [marker.name for marker in markers if not marker.exists()]
    check("H7: the parent's markers survive a subagent's compaction", not missing, missing)
    check("H7: no coordinator state printed into the subagent", "## Current state" not in result.stdout,
          result.stdout[-300:])
    rules_only = hook({}, "--subagent", cwd=repo).stdout
    rules_only = json.loads(rules_only)["hookSpecificOutput"]["additionalContext"] + "\n"
    for source in ("startup", "clear"):
        result = hook({"cwd": str(repo), "session_id": "p1", "source": source, "agent_id": "a1"})
        check(f"H7 {source}: a subagent gets the rules and no coordinator tail (state, slices, disk)",
              result.returncode == 0 and result.stdout == rules_only, result.stdout[len(rules_only) - 100:])
        missing = [marker.name for marker in markers if not marker.exists()]
        check(f"H7 {source}: the parent's markers survive", not missing, missing)
    hook({"cwd": str(repo), "session_id": "p1", "source": "compact"})
    gone = [marker.name for marker in markers if not marker.exists()]
    check("H7: the session's own compaction still clears them", len(gone) == len(markers), gone)


def test_odd_input(work: Path) -> None:
    repo = make_repo(work, "odd", "# State\n")
    for raw in ("[]", '"x"', "3"):
        for args in ((), ("--late",), ("--subagent",)):
            result = hook(raw, *args, cwd=repo)
            check(f"H10: {raw} on stdin {' '.join(args) or 'SessionStart'}: exits 0",
                  result.returncode == 0 and "AttributeError" not in result.stderr, result.stderr[-400:])


def test_cloud_marker(work: Path) -> None:
    """H8: a cloud session has no transcript; the coordinator's invocation is recorded in scratch instead."""
    repo = make_repo(work, "marker", "# State\n## Next\nShip it.\n")
    resume = "You are the coordinator. Continue where you were"

    def compact(session: str) -> str:
        return hook({"cwd": str(repo), "session_id": session, "source": "compact"}).stdout

    check("H8: no marker, no transcript: a compaction prints the full rules", has_rules(compact("none")))
    hook({"cwd": str(repo), "session_id": "typed", "hook_event_name": "UserPromptSubmit",
          "prompt": "/nonslop:coordinator plan the audit"}, "--late")
    out = compact("typed")
    check("H8: a typed coordinator command is marked: compaction prints the resume line and the state, not the rules",
          out.startswith(resume) and "Ship it." in out and not has_rules(out), out[:300])
    hook({"cwd": str(repo), "session_id": "skill", "hook_event_name": "PostToolUse", "tool_name": "Skill",
          "tool_input": {"skill": "nonslop:coordinator"}}, "--late")
    out = compact("skill")
    check("H8: the Skill tool call is marked too", out.startswith(resume) and not has_rules(out), out[:300])
    hook({"cwd": str(repo), "session_id": "other", "hook_event_name": "UserPromptSubmit",
          "prompt": "please read about /nonslop:coordinator"}, "--late")
    hook({"cwd": str(repo), "session_id": "sub", "agent_id": "a1", "hook_event_name": "UserPromptSubmit",
          "prompt": "/nonslop:coordinator"}, "--late")
    check("H8: a prompt that only mentions the skill, or a subagent's, is not marked",
          has_rules(compact("other")) and has_rules(compact("sub")))
    out = compact("typed")
    check("H8: the marker survives the compaction it served", out.startswith(resume), out[:300])
    clear = start_text(repo, "typed", "clear")
    check("H8: a coordinator's clear start prints the full rules, not the solo role",
          has_rules(clear) and ROLES in clear and SOLO not in clear, clear[:200])
    clear = start_text(repo, "other", "clear")
    check("H8: another session's clear start prints the short rules", has_rules(clear) and ROLES not in clear
          and SOLO in clear, clear[-600:])


def test_cloud_coordinator(work: Path) -> None:
    """A cloud session's start text reaches the model only through the late hooks: a coordinator's has the roles."""
    repo = make_repo(work, "cloud", "# State\n")
    env = {**os.environ, "CLAUDE_CODE_REMOTE": "true"}

    def late(session: str, event: str, **extra: str) -> str:
        sent = {"cwd": str(repo), "session_id": session, "hook_event_name": event, **extra}
        return json.loads(hook(sent, "--late", env=env).stdout)["hookSpecificOutput"]["additionalContext"]

    def is_full(text: str) -> bool:
        return has_rules(text) and ROLES in text and SOLO not in text

    out = late("coord", "UserPromptSubmit", prompt="/nonslop:coordinator plan it")
    check("cloud: a first prompt that starts the coordinator gets the full rules", is_full(out), out[-600:])
    hook({"cwd": str(repo), "session_id": "coord", "source": "compact"}, env=env)
    out = late("coord", "PostToolUse", tool_name="Bash")
    check("cloud: the first tool call after a coordinator's compaction gets them too", is_full(out), out[-600:])
    for name in ("first prompt", "first prompt after a compaction"):
        out = late("solo", "UserPromptSubmit", prompt="fix the typo")
        check(f"cloud: another session's {name} gets the short rules", has_rules(out) and ROLES not in out
              and SOLO in out, out[-600:])
        hook({"cwd": str(repo), "session_id": "solo", "source": "compact"}, env=env)


def test_remote_once(work: Path) -> None:
    """H9: a remote session gets the start context once, from whichever late hook runs first."""
    repo = make_repo(work, "remote", "# State\n")
    env = {**{k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE"}, "CLAUDE_CODE_REMOTE": "true"}

    def late(session: str, event: str) -> str:
        out = hook({"cwd": str(repo), "session_id": session, "hook_event_name": event}, "--late", env=env).stdout
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    check("H9: the first prompt prints the rules", has_rules(late("prompt-first", "UserPromptSubmit")))
    check("H9: the tool call after it stays silent", late("prompt-first", "PostToolUse") == "")
    check("H9: a first tool call prints the rules", has_rules(late("tool-first", "PostToolUse")))
    check("H9: the prompt after it stays silent", late("tool-first", "UserPromptSubmit") == "")
    start = hook({"cwd": str(repo), "session_id": "started", "source": "startup"}, env=env).stdout
    check("H9: a remote SessionStart prints the rules", has_rules(start), start[:200])
    check("H9: the first prompt after a remote SessionStart prints them again",
          has_rules(late("started", "UserPromptSubmit")))
    check("H9: and the tool call after it stays silent", late("started", "PostToolUse") == "")


def run_tests(work: Path) -> None:
    test_remote_once(work)
    test_cloud_marker(work)
    test_cloud_coordinator(work)
    test_print_small(work)
    test_main_rules(work)
    test_main_scratch(work)
    test_cap(work)
    test_cap_edge(work)
    test_cap_many_slices(work)
    test_unwritable_scratch(work)
    test_scratch_blocked_by_file(work)
    test_hanging_git(work)
    test_subagent_compaction(work)
    test_odd_input(work)


def main() -> int:
    return run("test-session-start-", run_tests, lambda: (results.count(True), results.count(False)))


if __name__ == "__main__":
    sys.exit(main())
