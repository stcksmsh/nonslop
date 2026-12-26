"""The post-edit hook shows each advisory once per session and file, and says what Stop will block on.

Run: python3 tests/test_quiet_warnings.py
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run

SLOP = PLUGIN / "tools" / "slopstop" / "slop.py"
ADVISORY = "These are advisory: Stop will not block on them."
BLOCKING = "Fix now; Stop will block on these."
MIXED = "Stop will block on those not marked (advisory)."
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[:400]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True)


def post(repo: Path, name: str, session: str | None = "s1", tools: str = "") -> str:
    """What the hook told the agent after an edit of `name`, "" when it said nothing."""
    payload = {"cwd": str(repo), "tool_name": "Write", "tool_input": {"file_path": str(repo / name), "content": ""}}
    if session:
        payload["session_id"] = session
    result = subprocess.run([sys.executable, str(SLOP), "hook", "post"], input=json.dumps(payload),
                            capture_output=True, text=True, check=False, env={**os.environ, "SLOP_ONLY_TOOLS": tools})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] if result.stdout.strip() else ""


def logged(repo: Path, rule: str) -> int:
    lines = (repo / ".git" / "slopstop" / "hits.jsonl").read_text(encoding="utf-8").splitlines()
    return sum(json.loads(line)["rule"] == rule for line in lines)


def body(work: Path) -> None:
    repo = work / "repo"
    git(work, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".slop.toml").write_text("[slop]\nlarge_file_lines = 5\n", encoding="utf-8")
    big = "".join(f"A{i} = {i}\n" for i in range(6))
    (repo / "big.py").write_text(big, encoding="utf-8")
    git(repo, "add", ".slop.toml", "big.py")
    git(repo, "commit", "-qm", "base")

    (repo / "big.py").write_text(big + "B = 1\n", encoding="utf-8")
    first = post(repo, "big.py")
    check("the first edit shows the size advisory", "file is 7 lines" in first, first)
    check("an advisory-only message does not promise a block", ADVISORY in first and "will block" not in first, first)
    (repo / "big.py").write_text("C = 1\n" + big + "B = 1\n", encoding="utf-8")
    again = post(repo, "big.py")
    check("a later edit is silent although the line and count moved", again == "", again)
    check("the hit log counts it once", logged(repo, "file-too-large") == 1, logged(repo, "file-too-large"))

    hedge = "# for n~ow this is enough\n".replace("~", "")  # the markers are masked so this file does not carry them
    (repo / "big.py").write_text(big + hedge, encoding="utf-8")
    new = post(repo, "big.py")
    check("a new advisory is shown", "hedge-comment" in new, new)
    check("without the one already shown", "file-too-large" not in new, new)
    (repo / "big.py").write_text(big + hedge + hedge, encoding="utf-8")
    copy = post(repo, "big.py")
    check("a second copy of a warned line is new", copy.count("[hedge-comment]") == 1, copy)
    check("the hit log counts each showing", logged(repo, "hedge-comment") == 2, logged(repo, "hedge-comment"))

    todo = "# TO~DO finish\n".replace("~", "")
    (repo / "big.py").write_text(big + hedge + todo, encoding="utf-8")
    block = post(repo, "big.py")
    check("a blocking finding promises the block", BLOCKING in block and "todo-added" in block, block)
    check("and is shown again after the next edit", "todo-added" in post(repo, "big.py"))
    check("the hit log counts each showing of it", logged(repo, "todo-added") == 2, logged(repo, "todo-added"))

    (repo / "new.py").write_text(hedge + todo, encoding="utf-8")
    mixed = post(repo, "new.py")
    check("a mixed message says which findings block",
          MIXED in mixed and "todo-added" in mixed and "hedge-comment" in mixed, mixed)

    (repo / "one.py").write_text(hedge, encoding="utf-8")
    check("another file has its own advisories", "hedge-comment" in post(repo, "one.py"))
    check("a new session sees it again", "hedge-comment" in post(repo, "one.py", "s2"))
    check("so does a call without a session id, every time",
          all("hedge-comment" in post(repo, "one.py", None) for _ in range(2)))
    state = repo / ".git" / "slopstop" / "advised.json"
    for label, junk in (("not JSON", b"{"), ("not UTF-8", b"\xff"), ("the wrong shape", b'{"session": "s2", "files": []}'),
                        ("nested too deeply", b"[" * 100000)):
        state.write_bytes(junk)
        out = post(repo, "one.py", "s2")
        check(f"state that is {label} shows the advisory again", "hedge-comment" in out, out)
    state.unlink()
    state.mkdir()
    out = post(repo, "one.py", "s2")
    check("state that cannot be read or written shows it too", "hedge-comment" in out, out)
    state.rmdir()

    # more advisories than one message holds: the cut ones are not recorded as shown
    many = "".join(f"# for n~ow case {i}\n" for i in range(10)).replace("~", "")
    (repo / "many.py").write_text(many, encoding="utf-8")
    full, rest = post(repo, "many.py"), post(repo, "many.py")
    check("the advisories past the cut come with the next edit",
          full.count("[hedge-comment]") == 8 and "+2 more" in full and rest.count("[hedge-comment]") == 2, rest)

    # an ast-grep finding's text is every line it matched; CI installs the tool
    if shutil.which("ast-grep"):
        (repo / "test_a.py").write_text("def test_a():\n    x = 1\n", encoding="utf-8")
        check("a multi-line advisory is shown",
              "py-test-no-assert" in post(repo, "test_a.py", tools="ast-grep"))
        (repo / "test_a.py").write_text("def test_a():\n    x = 2\n", encoding="utf-8")
        edited = post(repo, "test_a.py", tools="ast-grep")
        check("and not again after its body changes", edited == "", edited)
    else:
        print("skip multi-line advisory: ast-grep is not installed")

    config = (repo / ".slop.toml").read_text(encoding="utf-8")
    for limit in (0, -5):
        (repo / ".slop.toml").write_text(f"{config}max_findings = {limit}\n", encoding="utf-8")
        capped = post(repo, "new.py")
        check(f"max_findings {limit} still says that a finding blocks",
              "Stop will block on" in capped and "more (run `slop check`" in capped, capped)
    (repo / ".slop.toml").write_text(config, encoding="utf-8")

    stop = repo / ".git" / "slopstop" / "stop.json"
    stop.write_text('{"session": "other", "strikes": 1}', encoding="utf-8")
    post(repo, "one.py", "s3")
    check("the post hook leaves Stop's state alone",
          stop.read_text(encoding="utf-8") == '{"session": "other", "strikes": 1}')


if __name__ == "__main__":
    sys.exit(run("quiet-", body, lambda: (passed, failed)))
