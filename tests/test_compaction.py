"""PreCompact summary instructions and the SessionStart that follows a compaction, plus the state file
freshness warning.

Builds a throwaway repository with a bare `origin`, wires it, and feeds each hook the JSON Claude
Code would send. No model, no network. Run: python3 tests/test_compaction.py
"""
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, ROOT, run

CONFIG = """\
[state]
file = "docs/STATE.md"

[env]
scratch = ".claude/tmp"
"""
STATE = ("# State 2026-12-02\n## Goal\nShip the widget.\n## In flight (2026-12-02)\n- claude/widget built.\n"
         "## Next\n1. Review the widget.\n## Waiting on owner\nNothing.\n## Decisions\nAn old decision.\n")
RESUME = "You are the coordinator. Continue where you were"
WARNING = "WARNING: "
POINTER = "Full rules, project commands and project rules: run `nonslop rules`. State file: docs/STATE.md."
CORE = (PLUGIN / "rules" / "core.md").read_text(encoding="utf-8")
# What main (56ea414) printed for this fixture after the rules, on startup and /clear: the compaction
# handover must leave every other start byte-identical.
MAIN_TAIL = """\
## This project
- Slice branches are named `claude/<slice>`; only those are checked as finished slices at Stop.
- Scratch: `.claude/tmp/<agent id>/` in the main checkout (`main/` for the main session), not home or `/tmp`. Only what can be deleted at any time without loss; what must survive goes in the repo or the state file.
- Merge policy: the coordinator merges after verify passes, the separate review is clean or minor and holds for the head, and CI is green. Subagents never merge.

## Current state (docs/STATE.md)
# State 2026-12-02
## Goal
Ship the widget.
## In flight (2026-12-02)
- claude/widget built.
## Next
1. Review the widget.
## Waiting on owner
Nothing.
## Decisions
An old decision.

## Slices in flight (from the slice records)
- claude/widget: open; verify ok {head}; review clean {head}
Run `nonslop status` for pull requests, CI and worktrees before acting on these.

"""
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def hook(script: str, payload: dict, *args: str) -> tuple[int, str]:
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / script), *args], input=json.dumps(payload),
                            capture_output=True, text=True, check=False)
    return result.returncode, result.stdout


def cli(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), *args], cwd=cwd, capture_output=True,
                          text=True, check=False)


def clone(work: Path, origin: Path, name: str) -> Path:
    repo = work / name
    git(work, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    return repo


def make_repo(work: Path) -> tuple[Path, Path]:
    origin = work / "origin.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = clone(work, origin, "repo")
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".claude/tmp/\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "STATE.md").write_text(STATE, encoding="utf-8")
    git(repo, "add", ".nonslop.toml", ".gitignore", "docs/STATE.md")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    git(repo, "switch", "-qc", "claude/widget")
    (repo / "widget.py").write_text("W = 3\n", encoding="utf-8")
    git(repo, "add", "widget.py")
    git(repo, "commit", "-qm", "widget")
    git(repo, "push", "-q", "-u", "origin", "claude/widget")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    # Old branches with no record: one in a clean worktree, one whose worktree holds unsaved work.
    git(repo, "worktree", "add", "-q", "-b", "claude/clean", str(work / "wt-clean"), "main")
    git(repo, "push", "-q", "origin", "claude/clean")
    git(repo, "worktree", "add", "-q", "-b", "claude/dirty", str(work / "wt-dirty"), "main")
    (work / "wt-dirty" / "unsaved.py").write_text("U = 1\n", encoding="utf-8")
    # Worktrees never shown in the handover: a merged slice's, and one off the slice prefix.
    git(repo, "worktree", "add", "-q", "-b", "claude/old", str(work / "wt-old"), "main")
    git(repo, "worktree", "add", "-q", "-b", "feature/x", str(work / "wt-feature"), "main")
    (work / "wt-feature" / "unsaved.py").write_text("U = 1\n", encoding="utf-8")
    records = repo / ".claude" / "tmp" / "nonslop" / "slices"
    records.mkdir(parents=True)
    record = {"branch": "claude/widget", "status": "open", "scope_in": ["widget.py"], "done": [],
              "verify": {"sha": head, "ok": True}, "reviews": [{"sha": head, "verdict": "clean"}]}
    (records / "claude_widget.json").write_text(json.dumps(record), encoding="utf-8")
    (records / "claude_old.json").write_text(json.dumps({"branch": "claude/old", "status": "merged"}), encoding="utf-8")
    return origin, repo


def transcript(work: Path, name: str, entries: list[dict]) -> str:
    path = work / f"{name}.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return str(path)


def test_pre_compact(repo: Path) -> None:
    state = repo / ".claude" / "tmp" / "nonslop"
    for name, extra in (("main session", {}), ("subagent", {"agent_id": "a1"})):
        code, out = hook("pre_compact.py", {"cwd": str(repo), "session_id": "s1", "hook_event_name": "PreCompact",
                                            "trigger": "auto", **extra})
        check(f"pre_compact, {name}: exits 0", code == 0, code)
        check(f"pre_compact, {name}: prints summary instructions",
              "Keep, verbatim" in out and "step in progress" in out, out)
        # Nothing on disk keeps review findings or which PR a step waits on, so the summary must keep them.
        check(f"pre_compact, {name}: keeps findings and waited-on PR numbers",
              "Review findings, builder reports" in out and "which pull request numbers" in out, out)
        check(f"pre_compact, {name}: instructions under 10,000 characters", 0 < len(out) < 10_000, len(out))
        written = [path.name for path in state.glob("compact-*.md")]
        check(f"pre_compact, {name}: writes no snapshot file", not written, written)


def coordinator_transcripts(work: Path) -> dict[str, str]:
    return {
        "typed": transcript(work, "typed", [
            {"type": "user", "message": {"role": "user", "content": "<command-name>/nonslop:coordinator</command-name>"}}]),
        "skill": transcript(work, "skill", [
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": "nonslop:coordinator"}}]}}]),
        "builder": transcript(work, "builder", [
            {"type": "user", "message": {"role": "user", "content": "Do not run /nonslop:coordinator, you are a builder."}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "<command-name>/nonslop:coordinator</command-name>"}]}}]),
    }


def start(repo: Path, transcript_path: str, source: str = "compact", **extra: str) -> str:
    payload = {"cwd": str(repo), "session_id": "s1", "source": source, "transcript_path": transcript_path, **extra}
    return hook("session_start.py", payload)[1]


def test_session_start_compact(work: Path, repo: Path) -> None:
    paths = coordinator_transcripts(work)
    out = start(repo, paths["typed"])
    head = git(repo, "rev-parse", "origin/claude/widget")[:9]
    marks = [RESUME, "## Open slices (built after the compaction)", f"- claude/widget: open; head {head}; verify ok {head}",
             "## In flight (2026-12-02)", "## Next", "## Waiting on owner", POINTER]
    at = [out.find(mark) for mark in marks]
    check("coordinator compact: resume line, slices, In flight, Next, Waiting on owner, pointer, in order",
          out.startswith(RESUME) and -1 not in at and at == sorted(at), list(zip(marks, at, strict=True)))
    check("coordinator compact: no rules text", "**Roles**" not in out and CORE.splitlines()[0] not in out, out[:400])
    check("coordinator compact: other state sections left out",
          "Ship the widget." not in out and "An old decision." not in out, out)
    check("coordinator compact: dirty worktree with no record listed",
          f"- claude/dirty: no slice record; worktree {work / 'wt-dirty'} DIRTY" in out, out)
    check("coordinator compact: merged record and clean branch with no record left out",
          "claude/old" not in out and "claude/clean" not in out, out)
    check("compact, Skill tool coordinator: handover", start(repo, paths["skill"]).startswith(RESUME))
    out = start(repo, paths["builder"])
    check("compact, builder transcript: the main session's rules, no resume line", RESUME not in out
          and out.startswith("# nonslop\n" + CORE) and "**Roles**" not in out, out[:200])
    check("compact, no transcript: no resume line", RESUME not in start(repo, ""))
    check("compact, unreadable transcript: no resume line", RESUME not in start(repo, str(work / "missing.jsonl")))
    out = start(repo, paths["typed"], agent_id="a1")
    check("compact inside a subagent: full rules, no resume line",
          RESUME not in out and "**Roles**" in out and "Open slices (built" not in out, out[:200])


def test_compact_budget(work: Path, repo: Path) -> None:
    typed = coordinator_transcripts(work)["typed"]
    state = repo / "docs" / "STATE.md"
    real = (ROOT / "docs" / "STATE.md").read_text(encoding="utf-8")
    # Padded so the doubled state overflows the budget however short the real file is.
    filler = "- filler line that keeps the Next section over the compact budget.\n" * 130
    padded = real.replace("## Next\n", "## Next\n" + filler, 1)
    for name, text in (("this repo's state file", real), ("a state file twice its size", padded + padded)):
        state.write_text(text, encoding="utf-8")
        out = start(repo, typed)
        size = len(out.encode())
        check(f"compact output with {name}: at most 9000 bytes", size <= 9000, size)
        check(f"compact output with {name}: resume line, whole slice list and pointer kept",
              out.startswith(RESUME) and "- claude/widget: open" in out and "- claude/dirty" in out
              and out.rstrip().endswith(POINTER), out[-400:])
    check("doubled state: truncated with the file to read",
          "[truncated: read docs/STATE.md for the rest]" in out and "## Owner only" in real, out[-400:])
    state.write_text("# State\n## Goal\nNo working sections here.\n", encoding="utf-8")
    out = start(repo, typed)
    check("state without the sections: the rest still printed",
          out.startswith(RESUME) and "- claude/widget: open" in out and "No working sections" not in out
          and out.rstrip().endswith(POINTER), out)
    state.unlink()
    out = start(repo, typed)
    check("state file missing: the rest still printed", out.startswith(RESUME) and out.rstrip().endswith(POINTER), out)
    state.write_text(STATE, encoding="utf-8")


def test_compact_merge_policy(work: Path, repo: Path) -> None:
    typed = coordinator_transcripts(work)["typed"]
    config = repo / ".nonslop.toml"
    original = config.read_text(encoding="utf-8")
    ask = 'Merge policy: merges wait for the owner\'s "merge <n>".'
    check("compact, merge coordinator unset: auto policy line",
          "- Merge policy: the coordinator merges after verify" in start(repo, typed))
    config.write_text(original + '\n[merge]\ncoordinator = "ask"\n', encoding="utf-8")
    check("compact, merge coordinator ask: policy line printed", ask in start(repo, typed))
    state = repo / "docs" / "STATE.md"
    filler = "- filler line that keeps the Next section over the compact budget.\n" * 300
    state.write_text(STATE.replace("## Next\n", "## Next\n" + filler, 1), encoding="utf-8")
    out = start(repo, typed)
    check("compact, state over budget: policy line kept, output within 9000 bytes",
          ask in out and "[truncated:" in out and len(out.encode()) <= 9000, len(out.encode()))
    state.write_text(STATE, encoding="utf-8")
    config.write_text(original, encoding="utf-8")


def test_compact_robust(work: Path, repo: Path) -> None:
    typed = coordinator_transcripts(work)["typed"]
    nonslop_dir = repo / ".claude" / "tmp" / "nonslop"
    bad = nonslop_dir / "slices" / "claude_bad.json"
    bad.write_text(json.dumps({"branch": "claude/bad", "status": "open", "verify": "not a dict"}), encoding="utf-8")
    payload = {"cwd": str(repo), "session_id": "s1", "source": "compact", "transcript_path": typed}
    code, out = hook("session_start.py", payload)
    bad.unlink()
    check("malformed record: exit 0, error line in place of the slices, state still printed",
          code == 0 and out.startswith(RESUME) and "Could not read the slice records: AttributeError" in out
          and "claude/widget" not in out.split("## In flight")[0] and "## Next" in out, (code, out))
    log = nonslop_dir / "session-start.jsonl"
    check("malformed record: the error is logged", log.is_file()
          and "AttributeError" in log.read_text(encoding="utf-8"), log.read_text(encoding="utf-8") if log.is_file() else "")


def fake_git(work: Path) -> dict[str, str]:
    """Environment whose `git` logs each call (directory and arguments) and sleeps when asked."""
    bin_dir = work / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "git"
    script.write_text('#!/bin/sh\n[ -n "$FAKE_GIT_LOG" ] && echo "$(pwd -P) $*" >> "$FAKE_GIT_LOG"\n'
                      '[ -n "$FAKE_GIT_SLEEP" ] && sleep "$FAKE_GIT_SLEEP"\n'
                      f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


def test_compact_git_cost(work: Path, repo: Path) -> None:
    payload = json.dumps({"cwd": str(repo), "session_id": "s1", "source": "compact",
                          "transcript_path": coordinator_transcripts(work)["typed"]})
    env = fake_git(work)
    log = work / "git-calls.log"
    subprocess.run([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], input=payload, text=True,
                   capture_output=True, check=False, env={**env, "FAKE_GIT_LOG": str(log)})
    calls = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    skipped = [str(path.resolve()) for path in (repo, work / "wt-old", work / "wt-feature")]
    wasted = [call for call in calls if call.split(" ", 1)[0] in skipped and " status " in f"{call} "]
    check("coordinator compact: no unsaved-work git calls in worktrees that are not shown",
          bool(calls) and not wasted, wasted or calls)
    # Every git call hangs: the hook is killed at a short timeout, as Claude Code kills it at ten seconds.
    out_path = work / "killed.out"
    with out_path.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen([sys.executable, str(PLUGIN / "scripts" / "session_start.py")], stdin=subprocess.PIPE,
                                stdout=out, stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                                env={**env, "FAKE_GIT_SLEEP": "30"})
        proc.stdin.write(payload)
        proc.stdin.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    text = out_path.read_text(encoding="utf-8")
    check("coordinator compact killed while git runs: the resume line reached stdout", text.startswith(RESUME), text)


def test_state_subheadings(work: Path, repo: Path) -> None:
    state = repo / "docs" / "STATE.md"
    state.write_text("# State\n## In flight\n- first item\n### Sub detail\n#52 merged, worktree left.\n"
                     "- item after both\n## Decisions\nAn old decision.\n", encoding="utf-8")
    out = start(repo, coordinator_transcripts(work)["typed"])
    state.write_text(STATE, encoding="utf-8")
    check("compact: a ### subheading and a '#52' line stay inside the section",
          all(line in out for line in ("### Sub detail", "#52 merged, worktree left.", "- item after both"))
          and "An old decision." not in out, out)


def test_owner_only_heading(work: Path, repo: Path) -> None:
    state = repo / "docs" / "STATE.md"
    paths = coordinator_transcripts(work)
    new = "## Owner only (tags, releases, public)\nTag 0.2.55.\n"
    old = "## Waiting on owner\nNothing.\n"
    for name, text, want in (("new heading", STATE.replace(old, new), (new,)),
                             ("old heading", STATE, (old,)),
                             ("both headings", STATE + new, (old, new))):
        state.write_text(text, encoding="utf-8")
        out = start(repo, paths["typed"])
        check(f"coordinator compact: {name} injected", all(w in out for w in want), out[-500:])
    state.write_text(STATE, encoding="utf-8")


def test_other_starts_unchanged(repo: Path) -> None:
    head = git(repo, "rev-parse", "origin/claude/widget")[:9]
    roles = (PLUGIN / "rules" / "roles.md").read_text(encoding="utf-8")
    full_project, state = MAIN_TAIL.format(head=head).split("\n## Current state")
    project = ("## This project\n"
               "- Do the owner's task yourself. Coordinating, building or reviewing slices needs the full rules: run `nonslop rules`. Only the coordinator or owner merges.\n"
               '- No need to open `.nonslop.toml`: the commands and settings that matter are here.\n'
               '\n'
               '## Scratch\n'
               '`.claude/tmp/main/` already exists: put temporary files there, not in home or `/tmp`. Only what can be deleted without loss.\n'
               '\n')
    expected = "# nonslop\n" + CORE + "\n" + project + "## Current state" + state
    for source in ("startup", "clear"):
        out = hook("session_start.py", {"cwd": str(repo), "session_id": "u", "source": source})[1]
        check(f"{source}: byte-identical to the expected start", out == expected, out[len(CORE):])
    code, out = hook("session_start.py", {"cwd": str(repo), "session_id": "u"}, "--subagent")
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"] if code == 0 and out else ""
    check("--subagent: the full rules and nothing after them",
          context == "# nonslop\n" + CORE + "\n" + roles + "\n" + full_project, context[-400:])


def test_freshness(work: Path, origin: Path, repo: Path) -> None:
    def start_up() -> str:
        return hook("session_start.py", {"cwd": str(repo), "session_id": "f", "source": "startup"})[1]

    out = start_up()
    check("state identical to origin: no warning", WARNING not in out and "Ship the widget." in out, out[-400:])
    state = repo / "docs" / "STATE.md"
    state.write_text(STATE + "## Decisions\nLocal, not merged.\n", encoding="utf-8")
    out = start_up()
    check("local edit: warning, not behind, local file still printed",
          "WARNING: this docs/STATE.md has uncommitted or unmerged edits; trust it over origin/main:docs/STATE.md."
          in out
          and "Local, not merged." in out, out[-600:])
    state.write_text(STATE, encoding="utf-8")
    other = clone(work, origin, "other")
    (other / "docs" / "STATE.md").write_text(STATE + "## Next\nNewer.\n", encoding="utf-8")
    git(other, "commit", "-qam", "newer state")
    git(other, "push", "-q", "origin", "main")
    known = git(repo, "rev-parse", "origin/main")
    out = start_up()
    check("session start fetches nothing: a push it has not fetched is not reported and the ref stays",
          WARNING not in out and git(repo, "rev-parse", "origin/main") == known, out[-600:])
    status = cli("status", cwd=repo).stdout
    check("status fetches and prints the WARNING for a main checkout that is behind",
          f"WARNING: the main checkout's HEAD is 1 commit(s) behind origin/main: run `git -C {repo} checkout "
          "--detach origin/main`" in status and git(repo, "rev-parse", "origin/main") != known, status[-600:])
    lag = "the main checkout's HEAD is 1 commit(s) behind origin/main"
    out = start_up()
    check("behind, no local edits: detach to origin",
          f"WARNING: {lag}: run `git -C {repo} checkout --detach origin/main`, then read docs/STATE.md again." in out
          and "Newer." not in out and "trust it over" not in out, out[-600:])
    state.write_text(STATE + "## Decisions\nOnly copy.\n", encoding="utf-8")
    out = start_up()
    check("behind with uncommitted edits: checkout --merge keeps them",
          f"WARNING: this docs/STATE.md has uncommitted edits and {lag}: run "
          f"`git -C {repo} checkout --merge --detach origin/main` (merges the edits in; on a conflict resolve the "
          "markers keeping both sides), then trust the local file." in out and "Only copy." in out, out[-600:])
    git(repo, "commit", "-qam", "local state")
    out = start_up()
    check("behind with commits not on origin: merge keeps them, no detach",
          f"WARNING: this docs/STATE.md has commits not on origin/main and {lag}: run "
          f"`git -C {repo} merge origin/main` (keeps the commits; on a docs/STATE.md conflict keep both sides' "
          "content), then trust the local file." in out and "--detach" not in out and "Only copy." in out,
          out[-600:])
    git(repo, "remote", "set-url", "origin", str(work / "gone.git"))
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-parse", "HEAD"))
    state.write_text(STATE + "edited offline\n", encoding="utf-8")
    out = start_up()
    check("origin unreachable: the warning comes from the refs there, state still printed",
          "uncommitted or unmerged edits" in out and "edited offline" in out, out[-600:])
    status = cli("status", cwd=repo).stdout
    check("status offline says nothing about the state file", WARNING not in status and status, status[-600:])
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    out = start_up()
    check("no origin/main ref: no warning", WARNING not in out and "edited offline" in out, out[-400:])


def test_long_state(repo: Path) -> None:
    state = repo / "docs" / "STATE.md"
    sent = {"cwd": str(repo), "session_id": "l", "source": "startup"}
    for name, text in (("more than 80 lines", "# State\n" + "- long line\n" * 90),
                       ("more bytes than the hook output holds", "# State\n" + ("- long line " + "x" * 400 + "\n") * 30)):
        state.write_text(text, encoding="utf-8")
        out = hook("session_start.py", sent)[1]
        check(f"state of {name}: its path and none of its text",
              f"Too long to print here: read `{state}`." in out and "long line" not in out, out[-600:])
    state.write_text("# State\n" + "- kept line\n" * 20, encoding="utf-8")
    out = hook("session_start.py", sent)[1]
    check("a state that fits is printed whole", out.count("- kept line") == 20 and "Too long" not in out, out[-600:])
    state.write_text(STATE, encoding="utf-8")


def test_not_wired(work: Path) -> None:
    plain = work / "plain"
    plain.mkdir()
    git(plain, "init", "-q")
    for script in ("pre_compact.py", "session_start.py"):
        code, out = hook(script, {"cwd": str(plain), "session_id": "s1", "source": "compact"})
        check(f"not wired: {script} prints nothing", code == 0 and out == "", out[:200])


def run_tests(work: Path) -> None:
    origin, repo = make_repo(work)
    test_pre_compact(repo)
    test_other_starts_unchanged(repo)
    test_session_start_compact(work, repo)
    test_owner_only_heading(work, repo)
    test_compact_budget(work, repo)
    test_compact_merge_policy(work, repo)
    test_compact_robust(work, repo)
    test_compact_git_cost(work, repo)
    test_state_subheadings(work, repo)
    test_long_state(repo)
    test_freshness(work, origin, repo)
    test_not_wired(work)


def main() -> int:
    return run("test-compaction-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
