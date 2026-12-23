"""slop_stop.py judges a plain session (no slice, no coordinator) on the files it changed itself.

Run: python3 tests/test_plain_slop.py
"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
nonslop_config = importlib.import_module("nonslop_config")
slices = importlib.import_module("slices")
slop_stop = importlib.import_module("slop_stop")

CONFIG = """\
[commands]
test = ""

[env]
scratch = "scratch"
"""
CLEAN = "def one():\n    return 1\n"
BAD = "def one():\n    try:\n        return 1\n    except Exception:\n        pass\n"
BAD_TOO = BAD + "\n\ndef two():\n    try:\n        return 2\n    except ValueError:\n        pass\n"
ENV = {key: value for key, value in os.environ.items() if key != "CLAUDE_CODE_REMOTE"}
passed = failed = 0


def branchy(score: int) -> str:
    """A function of cyclomatic complexity `score`."""
    body = "".join(f"    if x == {i}:\n        x += {i}\n" for i in range(score - 1))
    return f"def one(x=0):\n{body}    return x\n"


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:600]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                   capture_output=True, check=True)


def write(path: Path, name: str, text: str) -> None:
    (path / name).parent.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text, encoding="utf-8")


def commit(path: Path, name: str, text: str) -> None:
    write(path, name, text)
    git(path, "add", name)
    git(path, "commit", "-qm", f"Change {name}")


def repo(work: Path, name: str, config: str = CONFIG) -> Path:
    path = work / name
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@example.invalid")
    write(path, ".nonslop.toml", config)
    write(path, ".gitignore", "scratch/\n.claude/\n__pycache__/\n")
    write(path, "app.py", CLEAN)
    git(path, "add", ".nonslop.toml", ".gitignore", "app.py")
    git(path, "commit", "-qm", "base")
    return path


def cloned(work: Path, name: str) -> tuple[Path, Path]:
    """A repository with an `origin`, and a second clone of it that stands for another person."""
    path = repo(work, name)
    origin = work / f"{name}.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    git(path, "remote", "add", "origin", str(origin))
    git(path, "push", "-q", "-u", "origin", "main")
    git(path, "remote", "set-head", "origin", "main")
    other = work / f"{name}-other"
    git(work, "clone", "-q", str(origin), str(other))
    return path, other


def hook(script: str, payload: dict, *args: str) -> tuple[int, str, str]:
    result = subprocess.run([sys.executable, str(PLUGIN / "scripts" / script), *args], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env=ENV)
    return result.returncode, result.stdout, result.stderr


def start(path: Path, session: str = "s") -> None:
    code, _, err = hook("session_start.py", {"cwd": str(path), "session_id": session,
                                             "hook_event_name": "SessionStart", "source": "startup"})
    assert code == 0, err


def payload(path: Path, session: str = "s", active: bool = False, message: str = "done") -> dict:
    return {"cwd": str(path), "session_id": session, "hook_event_name": "Stop", "stop_hook_active": active,
            "last_assistant_message": message}


def stop(path: Path, session: str = "s", active: bool = False, message: str = "done") -> tuple[int, str, str]:
    return hook("slop_stop.py", payload(path, session, active, message))


def quiet(result: tuple[int, str, str]) -> bool:
    return result[0] == 0 and result[1] == "" and "Traceback" not in result[2]


def test_blocks_then_passes(work: Path) -> None:
    for n, branch in enumerate(("main", "feature/x", "claude/x")):
        for how in ("uncommitted", "committed"):
            path = repo(work, f"b{n}-{how}")
            if branch != "main":
                git(path, "checkout", "-q", "-b", branch)
            start(path)
            (commit if how == "committed" else write)(path, "app.py", BAD)
            code, _, err = stop(path)
            where = f"{how} on {branch}"
            check(f"a finding {where} blocks a plain session",
                  code == 2 and "app.py:4" in err and "files this session changed" in err
                  and "do not undo it: tell the user" in err and "older than" not in err, (code, err))
            check(f"and asks for the full report again {where}", "give your full final report again" in err, err)
            (commit if how == "committed" else write)(path, "app.py", CLEAN + "\n\nTWO = 2\n")
            result = stop(path, active=True)
            check(f"and it passes once fixed {where}", quiet(result), result)


def test_work_from_before_the_start(work: Path) -> None:
    path = repo(work, "before")
    write(path, "app.py", BAD)
    write(path, "new.py", BAD)
    start(path)
    write(path, "note.py", CLEAN)
    result = stop(path)
    check("uncommitted and untracked work from before the start is never blamed", quiet(result), result)
    git(path, "add", "app.py", "new.py", "note.py")
    git(path, "commit", "-qm", "Commit what was there")
    result = stop(path)
    check("not even when the session commits it untouched", quiet(result), result)
    write(path, "app.py", BAD + "\nTWO = 2\n")
    code, _, err = stop(path)
    check("a file changed again is judged whole, and the message says it may be older",
          code == 2 and "new.py" not in err and "older than it: app.py" in err, (code, err))


def test_pulled_commits(work: Path) -> None:
    for n, branch in enumerate(("main", "feature/x")):
        path, other = cloned(work, f"pull{n}")
        if branch != "main":
            git(path, "checkout", "-q", "-b", branch)
            git(path, "push", "-q", "-u", "origin", branch)
            git(other, "fetch", "-q")
            git(other, "checkout", "-q", branch)
        start(path)
        commit(other, "theirs.py", BAD)
        git(other, "push", "-q")
        git(path, "pull", "-q", "--ff-only")
        result = stop(path)
        check(f"findings in pulled commits are not blamed on {branch}", quiet(result), result)
        commit(path, "mine.py", CLEAN)
        commit(other, "theirs2.py", BAD)
        git(other, "push", "-q")
        git(path, "pull", "-q", "--no-rebase", "--no-edit")
        result = stop(path)
        check(f"nor after a merge of them on {branch}", quiet(result), result)
    path, other = cloned(work, "rebased")
    start(path)
    commit(path, "mine.py", BAD)
    commit(other, "theirs.py", BAD)
    git(other, "push", "-q")
    git(path, "pull", "-q", "--rebase")
    code, _, err = stop(path)
    check("after pull --rebase the session's own commit is judged and the pulled one is not",
          code == 2 and "mine.py" in err and "theirs.py" not in err, (code, err))


def test_pushed_commits(work: Path) -> None:
    path, _ = cloned(work, "pushed")
    git(path, "checkout", "-q", "-b", "feature/x")
    start(path)
    commit(path, "mine.py", BAD)
    git(path, "push", "-q", "-u", "origin", "feature/x")
    code, _, err = stop(path)
    check("work committed and pushed to its own branch is judged", code == 2 and "mine.py" in err, (code, err))
    path, _ = cloned(work, "pushed-main")
    start(path)
    commit(path, "mine.py", BAD)
    git(path, "push", "-q")
    result = stop(path)
    check("commits already on the remote default branch are not", quiet(result), result)


def test_branch_switch(work: Path) -> None:
    path = repo(work, "switch")
    git(path, "checkout", "-q", "-b", "old")
    commit(path, "old.py", BAD)
    git(path, "checkout", "-q", "main")
    commit(path, "main.py", CLEAN)
    start(path)
    git(path, "checkout", "-q", "old")
    write(path, "note.py", CLEAN)
    result = stop(path)
    check("after a switch to a branch without the start commit only uncommitted work counts", quiet(result), result)


def test_repeat_and_active(work: Path) -> None:
    path = repo(work, "repeat")
    start(path)
    write(path, "app.py", BAD)
    first = stop(path)[0]
    code, out, _ = stop(path, active=True)
    check("the same findings again let it stop and are named", (first, code) == (2, 0) and "app.py:4" in out,
          (first, code, out))
    result = stop(path)
    check("and are named only once", quiet(result), result)
    write(path, "app.py", "\n" + BAD)
    result = stop(path)
    check("a finding that only moved never blocks twice, nor is it named again", quiet(result), result)
    write(path, "app.py", BAD)
    write(path, "more.py", BAD_TOO)
    code, _, err = stop(path)
    check("new findings block once more", code == 2 and "more.py" in err, (code, err))

    path = repo(work, "active")
    start(path)
    write(path, "app.py", BAD)
    code, out, _ = stop(path, active=True)
    check("never blocked when stop_hook_active is set, and the finding is named", code == 0 and "app.py:4" in out,
          (code, out))


def test_never_judged(work: Path) -> None:
    path = repo(work, "coord")
    start(path)
    write(path, "scratch/nonslop/sessions/s.coord", "")
    write(path, "app.py", BAD)
    result = stop(path)
    check("a coordinator session is never blocked", quiet(result), result)

    path = repo(work, "off", CONFIG + "[done]\nplain = false\n")
    start(path)
    write(path, "app.py", BAD)
    result = stop(path)
    check("[done] plain = false turns it off", quiet(result), result)

    path = repo(work, "advisory", CONFIG + '[slop]\nwarn = ["silent-fallback", "ruff:*"]\n')
    start(path)
    write(path, "app.py", BAD)
    result = stop(path)
    check("advisory findings never block", quiet(result), result)

    path = repo(work, "gate")
    start(path)
    write(path, "ruff.toml", "line-length = 200\n")
    found = subprocess.run([sys.executable, str(slices.SLOP), "check", "--base", "HEAD", "--json"], cwd=path,
                           capture_output=True, text=True, check=False)
    result = stop(path)
    check("a gate-tampered finding does not count here", "gate-tampered" in found.stdout and quiet(result),
          (found.stdout, result))

    path = repo(work, "no-start")
    write(path, "app.py", BAD)
    result = stop(path)
    check("a session with no start record is not judged", quiet(result), result)
    start(path, "old")
    (path / "scratch" / "nonslop" / "sessions" / "old.start").unlink()
    write(path, "app.py", BAD_TOO)
    result = stop(path, "old")
    check("nor one whose record is from before this check", quiet(result), result)

    path = repo(work, "asking")
    start(path)
    write(path, "app.py", BAD)
    result = stop(path, message="BLOCKED: which one?")
    check("a BLOCKED message lets it stop", quiet(result), result)


def test_unchanged(work: Path) -> None:
    path = repo(work, "same")
    write(path, "app.py", BAD)
    start(path)
    real, calls = slop_stop.slop_findings, []
    slop_stop.slop_findings = lambda *args: calls.append(args) or []
    config, root = nonslop_config.load_config(path)
    try:
        code = slop_stop.check(payload(path), False, config, root, [])
        check("nothing runs on the tree of the start", code == 0 and not calls, (code, calls))
        write(path, "note.py", CLEAN)
        slop_stop.check(payload(path), False, config, root, [])
        slop_stop.check(payload(path), False, config, root, [])
        check("nor again on the tree of the last judged stop", len(calls) == 1, calls)
    finally:
        slop_stop.slop_findings = real


def in_process(path: Path) -> tuple[int, str]:
    config, root = nonslop_config.load_config(path)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = slop_stop.check(payload(path), False, config, root, [])
    return code, out.getvalue()


def test_crash_and_limit(work: Path) -> None:
    broken, slow = work / "broken.py", work / "slow.py"
    broken.write_text("raise SystemExit('slopstop: broken')\n", encoding="utf-8")
    slow.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    real, limit = slices.SLOP, slop_stop.PLAIN_LIMIT_S
    try:
        path = repo(work, "crash")
        start(path)
        write(path, "app.py", BAD)
        slices.SLOP = broken
        code, out = in_process(path)
        check("a crash never blocks and is told", code == 0 and "crashed" in out and "broken" in out, (code, out))
        write(path, "note.py", CLEAN)
        code, out = in_process(path)
        check("and told once", code == 0 and out == "", (code, out))

        path = repo(work, "slow")
        start(path)
        write(path, "app.py", BAD)
        slices.SLOP, slop_stop.PLAIN_LIMIT_S = slow, 1
        code, out = in_process(path)
        check("a check over the time limit never blocks and is told", code == 0 and "did not end in 1 s" in out,
              (code, out))
        write(path, "note.py", CLEAN)
        slices.SLOP = broken
        code, out = in_process(path)
        check("and is not run again in the session", code == 0 and out == "", (code, out))
    finally:
        slices.SLOP, slop_stop.PLAIN_LIMIT_S = real, limit


def test_shadowing_module(work: Path) -> None:
    path = repo(work, "shadow")
    start(path)
    write(path, "fnmatch.py", "raise SystemExit(0)\n")
    write(path, "app.py", BAD)
    code, _, err = stop(path)
    check("a file of the judged tree cannot stand in for a module of the check", code == 2 and "app.py" in err,
          (code, err))


SIGNER = """#!/usr/bin/env python3
import sys
if "--verify" in sys.argv:
    print("[GNUPG:] GOODSIG 0 t")
    print("gpg: Signature made today", file=sys.stderr)
else:
    sys.stdin.read()
    print("[GNUPG:] SIG_CREATED ", file=sys.stderr)
    print("-----BEGIN PGP SIGNATURE-----\\nx\\n-----END PGP SIGNATURE-----")
"""
LONG = """def total(items):
    result = 0
    for item in items:
        price = item["price"]
        count = item["count"]
        if count > 0:
            result += price * count
        else:
            result -= price
    if result < 0:
        result = 0
    return round(result, 2)
"""
COPY = LONG.replace("total", "amount").replace("item", "row").replace("result", "acc")


def resume(path: Path, session: str = "s", **extra: str) -> tuple[int, str, str]:
    return hook("session_start.py", {"cwd": str(path), "session_id": session, "hook_event_name": "SessionStart",
                                     "source": "resume", **extra}, "--resume")


def test_resume(work: Path) -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    check("hooks.json runs --resume on a resumed session",
          any(g["matcher"] == "resume" and g["hooks"][0]["command"].endswith("session_start.py --resume")
              for g in hooks), hooks)
    path = repo(work, "resume")
    start(path)
    stop(path)
    write(path, "app.py", BAD)
    record = path / "scratch" / "nonslop" / "sessions"
    tree = (record / "s.txt").read_bytes()
    old = (record / "s.start").read_bytes()
    result = resume(path, agent_id="a1")
    check("a subagent's resume leaves the parent's data", quiet(result) and (record / "s.start").read_bytes() == old,
          result)
    result = resume(path)
    check("a resume prints nothing and leaves the tree record", result == (0, "", "")
          and (record / "s.txt").read_bytes() == tree and (record / "s.start").read_bytes() != old, result)
    write(path, "other.py", CLEAN)
    result = stop(path)
    check("work done between the sessions is not blamed", quiet(result), result)
    (path / ".git" / "index").write_bytes(b"not an index")
    result = resume(path)
    check("a resume that cannot take the data removes the old", result[0] == 0 and not (record / "s.start").exists(),
          result)


def test_fixed_and_written_again(work: Path) -> None:
    path = repo(work, "again")
    start(path)
    write(path, "app.py", BAD)
    first = stop(path)[0]
    write(path, "app.py", CLEAN + "\n\nTWO = 2\n")
    second = stop(path, active=True)[0]
    write(path, "app.py", BAD)
    third = stop(path)[0]
    check("a finding fixed and then written again blocks again", (first, second, third) == (2, 0, 2),
          (first, second, third))


def test_clone_line_moves(work: Path) -> None:
    path = repo(work, "clone")
    commit(path, "app.py", LONG)
    start(path)
    write(path, "copy.py", COPY)
    code, _, err = stop(path)
    check("a copied function blocks", code == 2 and "copy.py" in err and "app.py:" in err, (code, err))
    write(path, "app.py", "ONE = 1\n\n\n" + LONG)
    code, out, err = stop(path)
    check("and does not block again when the original moves", code == 0, (code, out, err))


def test_git_config(work: Path) -> None:
    for key in ("diff.mnemonicPrefix", "diff.noprefix"):
        path = repo(work, key)
        git(path, "config", key, "true")
        start(path)
        write(path, "app.py", BAD)
        code, _, err = stop(path)
        check(f"a finding in a tracked file blocks with {key}", code == 2 and "app.py:4" in err, (code, err))
    path = repo(work, "signed")
    signer = work / "signer.py"
    signer.write_text(SIGNER, encoding="utf-8")
    signer.chmod(0o755)
    for key, value in (("gpg.program", str(signer)), ("log.showSignature", "true")):
        git(path, "config", key, value)
    start(path)
    write(path, "app.py", BAD)
    git(path, "commit", "-qS", "-am", "Signed")
    code, _, err = stop(path)
    check("a signed commit with log.showSignature is judged", code == 2 and "Traceback" not in err, (code, err))


def test_broken_record(work: Path) -> None:
    path = repo(work, "broken-record")
    start(path)
    write(path, "app.py", BAD)
    record = path / "scratch" / "nonslop" / "sessions" / "s.start"
    good = json.loads(record.read_text(encoding="utf-8"))
    for data in ({"top": good["top"]}, {**good, "since": "now"}):
        record.write_text(json.dumps(data), encoding="utf-8")
        result = stop(path)
        check(f"a start record with {sorted(data)} and since={data.get('since')!r} is no start data", quiet(result),
              result)


def test_written_during_the_check(work: Path) -> None:
    path = repo(work, "during")
    start(path)
    write(path, "note.py", CLEAN)
    real, calls = slop_stop.slop_findings, []

    def slow(*args: object) -> list:
        calls.append(args)
        write(path, "late.py", f"LATE = {len(calls)}\n")
        return []

    slop_stop.slop_findings = slow
    try:
        in_process(path)
        in_process(path)
        check("a file written while the check runs is judged at the next stop", len(calls) == 2, calls)
    finally:
        slop_stop.slop_findings = real


def test_older_commits(work: Path) -> None:
    path = repo(work, "older")
    git(path, "checkout", "-q", "-b", "feature")
    write(path, "app.py", BAD)
    subprocess.run(["git", "commit", "-qam", "Old work"], cwd=path, check=True,
                   env={**ENV, "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"})
    git(path, "checkout", "-q", "main")
    start(path)
    git(path, "checkout", "-q", "feature")
    write(path, "app.py", BAD + "\nTWO = 2\n")
    code, _, err = stop(path)
    check("a finding from commits that are not the session's gets the note",
          code == 2 and "older than it: app.py" in err, (code, err))


def test_pull_by_path(work: Path) -> None:
    path, other = cloned(work, "by-path")
    start(path)
    commit(other, "theirs.py", BAD)
    git(other, "push", "-q")
    git(path, "pull", "-q", "--ff-only", str(work / "by-path.git"), "main")
    result = stop(path)
    check("commits pulled from a path are not blamed", quiet(result), result)


def test_odd_places(work: Path) -> None:
    path = work / "empty"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    write(path, ".nonslop.toml", CONFIG)
    write(path, ".gitignore", "scratch/\n")
    start(path)
    write(path, "app.py", BAD)
    code, _, err = stop(path)
    check("a repository with no commit yet is judged", code == 2 and "app.py" in err and "Traceback" not in err,
          (code, err))

    path = repo(work, "names")
    (path / "sub").mkdir()
    start(path / "sub")
    write(path, "sub/my café.py", BAD)
    code, _, err = stop(path / "sub")
    check("a session started in a subfolder, a name with a space and a non-ASCII letter",
          code == 2 and "sub/my café.py:4" in err and "Traceback" not in err, (code, err))

    path = repo(work, "scratch-file")
    write(path, "scratch", "")
    write(path, "app.py", BAD)
    result = stop(path)
    check("an unusable scratch gives no block and no traceback", result[0] == 0 and "Traceback" not in result[2],
          result)


def test_function_growth(work: Path) -> None:
    path = repo(work, "growth")
    start(path)
    write(path, "app.py", branchy(20))
    code, _, err = stop(path)
    check("a function grown far blocks a plain session",
          code == 2 and "`one` grew from complexity 1 to 20" in err and "heuristic" in err, (code, err))
    code, out, err = stop(path, active=True)
    check("then it is let go with a note to the user", code == 0 and "grew from complexity 1 to 20" in out,
          (code, out, err))
    write(path, "app.py", branchy(22))
    result = stop(path)
    check("growing it further does not block again", result[0] == 0 and result[2] == "", result)


def run_tests(work: Path) -> None:
    test_function_growth(work)
    test_blocks_then_passes(work)
    test_work_from_before_the_start(work)
    test_pulled_commits(work)
    test_pushed_commits(work)
    test_branch_switch(work)
    test_repeat_and_active(work)
    test_never_judged(work)
    test_unchanged(work)
    test_crash_and_limit(work)
    test_shadowing_module(work)
    test_odd_places(work)
    test_resume(work)
    test_fixed_and_written_again(work)
    test_clone_line_moves(work)
    test_git_config(work)
    test_broken_record(work)
    test_written_during_the_check(work)
    test_older_commits(work)
    test_pull_by_path(work)


def main() -> int:
    return run("test-plain-slop-", run_tests, lambda: (passed, failed))


if __name__ == "__main__":
    sys.exit(main())
