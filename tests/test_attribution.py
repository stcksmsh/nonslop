"""No Claude attribution: `slice verify` fails on a slice commit that credits Claude, the merge guard refuses a
pull request whose title or body does, and `[rules] no_attribution = false` turns both off.
Run: python3 tests/test_attribution.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import ROOT, run

sys.path.insert(0, str(ROOT / "scripts"))
from nonslop_config import ConfigError, attribution_lines, no_attribution

BIN = ROOT / "cli" / "nonslop"
PY = sys.executable
passed = failed = 0

CONFIG = f"[slice]\nmax_in_flight = 9\n[commands]\ntest = '{PY} -c pass'\n[verify]\nrun = ['test']\n"
OPT_OUT = "[rules]\nno_attribution = false\n"
TRAILER = "Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>"
GENERATED = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
# `slice verify` first waits on this host's machine gate; these tests judge verify, not the host.
OPEN_GATE = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import gate; gate.evaluate = lambda path: 0; "
             "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def nonslop(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-c", OPEN_GATE, str(ROOT / "scripts"), str(BIN), *args], cwd=repo,
                          capture_output=True, text=True, check=False)


def matching() -> None:
    check("a Co-Authored-By trailer naming Claude is attribution", attribution_lines(f"fix\n\n{TRAILER}\n") == [TRAILER])
    check("the trailer is matched in any case", bool(attribution_lines("co-authored-by: CLAUDE <x@y>")))
    check("a trailer with only the anthropic noreply address is attribution",
          bool(attribution_lines("Co-authored-by: Bot <noreply@anthropic.com>")))
    check("the Generated with [Claude Code](...) line is attribution", attribution_lines(f"body\n\n{GENERATED}") == [GENERATED])
    check("a plain Generated with Claude Code line is attribution", bool(attribution_lines("generated with claude code")))
    check("a commit body naming a Claude Code plugin is not attribution",
          attribution_lines("Add a Claude Code plugin\n\nThis is a Claude Code plugin for Claude.\n") == [])
    check("a human Co-Authored-By trailer is not attribution",
          attribution_lines("fix\n\nCo-Authored-By: Jane Doe <jane@example.com>\n") == [])
    check("anthropic.com in body text, not in a trailer, is not attribution",
          attribution_lines("See noreply@anthropic.com and https://anthropic.com for details.") == [])
    check("no_attribution is on by default", no_attribution({}) is True and no_attribution({"rules": {"notes": []}}) is True)
    check("no_attribution = false turns it off", no_attribution({"rules": {"no_attribution": False}}) is False)
    try:
        no_attribution({"rules": {"no_attribution": "no"}})
        check("a no_attribution that is not a boolean is a config error", False)
    except ConfigError as error:
        check("a no_attribution that is not a boolean is a config error", "[rules].no_attribution" in str(error), error)


def make_repo(work: Path, name: str, config: str) -> Path:
    origin = work / f"{name}.git"
    git(work, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = work / name
    git(work, "clone", "-q", str(origin), str(repo))
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def app():\n    return 1\n", encoding="utf-8")
    (repo / ".nonslop.toml").write_text(config, encoding="utf-8")
    git(repo, "add", ".gitignore", "src/app.py", ".nonslop.toml")
    git(repo, "commit", "-qm", "base", "-m", TRAILER)  # on the default branch already: never checked
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def slice_branch(repo: Path, slug: str, messages: list[list[str]]) -> list[str]:
    """Register slice `slug`, make one commit per message (each a list of paragraphs), push; return the shas."""
    brief = repo / ".claude" / "briefs" / f"{slug}.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: src/\n\n"
                     f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n", encoding="utf-8")
    result = nonslop(repo, "slice", "new", str(brief), "--force")
    assert result.returncode == 0, result.stdout + result.stderr
    tree = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"claude/{slug}", str(tree), "origin/main")
    shas = []
    for n, paragraphs in enumerate(messages):
        (tree / "src" / f"{slug}{n}.py").write_text(f"print({n})\n", encoding="utf-8")
        git(tree, "add", f"src/{slug}{n}.py")
        git(tree, "commit", "-q", *[arg for text in paragraphs for arg in ("-m", text)])
        shas.append(git(tree, "rev-parse", "HEAD"))
    git(tree, "push", "-q", "-u", "origin", f"claude/{slug}")
    return shas


def verify(work: Path) -> None:
    messages = [["Add the app entry point", TRAILER], ["Add a Claude Code plugin manifest", GENERATED]]
    repo = make_repo(work, "on", CONFIG)
    shas = slice_branch(repo, "credit", messages)
    result = nonslop(repo, "slice", "verify", "claude/credit")
    out = result.stdout + result.stderr
    check("verify fails naming the commit with a Claude Co-Authored-By trailer",
          result.returncode == 1 and f"FAIL attribution: {shas[0][:9]} {TRAILER}" in result.stdout, out)
    check("verify fails naming the commit with a Generated with Claude Code line",
          f"FAIL attribution: {shas[1][:9]} {GENERATED}" in result.stdout, out)
    check("the failure says how to fix it", "set `[rules] no_attribution = false`" in result.stdout, out)
    base = git(repo, "rev-parse", "origin/main")[:9]
    check("a commit already on the default branch is not checked",
          f"attribution: {base}" not in out and result.stdout.count(TRAILER) == 1, out)

    shas = slice_branch(repo, "clean", [["Add a Claude Code plugin", "Co-Authored-By: Jane Doe <jane@example.com>",
                                         "Mentions noreply@anthropic.com in passing."]])
    result = nonslop(repo, "slice", "verify", "claude/clean")
    check("a Claude Code plugin in prose and a human co-author pass verify",
          result.returncode == 0 and "attribution" not in result.stdout, result.stdout + result.stderr)

    repo = make_repo(work, "off", CONFIG + OPT_OUT)
    slice_branch(repo, "credit", messages)
    result = nonslop(repo, "slice", "verify", "claude/credit")
    check("with no_attribution = false the same commits pass verify",
          result.returncode == 0 and "attribution" not in result.stdout, result.stdout + result.stderr)

    repo = make_repo(work, "bad", CONFIG + "[rules]\nno_attribution = 'no'\n")
    slice_branch(repo, "credit", messages[:1])
    result = nonslop(repo, "slice", "verify", "claude/credit")
    check("a no_attribution that is not a boolean fails verify naming the key",
          result.returncode == 1 and "FAIL .nonslop.toml: [rules].no_attribution must be true or false" in result.stdout,
          result.stdout + result.stderr)


FAKE_GH = """\
import json, os, re, sys
args = sys.argv[1:]
if args[:1] != ["api"] or len(args) != 2:
    sys.exit(4)
path, head = args[1], "%s"
base = "repos/{owner}/{repo}/"
if path == base + "pulls/5":
    pull = json.loads(open(os.environ["FAKE_PR"], encoding="utf-8").read())
    print(json.dumps({"number": 5, "head": {"ref": "feature/x", "sha": head}, "state": "open", "merged_at": None, **pull}))
elif path.startswith(base + "commits/" + head + "/check-runs?"):
    print(json.dumps({"total_count": 1, "check_runs": [{"name": "ci", "status": "completed", "conclusion": "success"}]}))
elif path.startswith(base + "commits/" + head + "/status?"):
    print(json.dumps({"state": "pending", "statuses": []}))
else:
    sys.exit(1)
"""


def merge_guard(work: Path) -> None:
    repo = work / "guarded"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    (repo / ".nonslop.toml").write_text(CONFIG, encoding="utf-8")
    git(repo, "add", ".gitignore", ".nonslop.toml")
    git(repo, "commit", "-qm", "base")
    head = git(repo, "rev-parse", "HEAD")
    bin_dir = work / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!{PY}\n" + FAKE_GH % head, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    pr_file = work / "pr.json"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_PR": str(pr_file)}

    def merge(title: str, body: str) -> str:
        pr_file.write_text(json.dumps({"title": title, "body": body}), encoding="utf-8")
        payload = {"cwd": str(repo), "session_id": "m", "tool_name": "Bash",
                   "tool_input": {"command": "gh pr merge 5 --squash"}}
        return subprocess.run([PY, str(ROOT / "scripts" / "guard.py")], input=json.dumps(payload), capture_output=True,
                              text=True, check=False, env=env).stdout

    body = f"Adds the parser.\n\n{GENERATED}\n"
    out = merge("Add the parser", body)
    check("the merge guard denies a pull request whose body has the Generated with Claude Code line",
          '"deny"' in out and "credits Claude" in out and "-F body=@<file>" in out, out)
    out = merge("Add the parser (generated with Claude Code)", "Adds the parser.")
    check("the merge guard denies a pull request whose title carries attribution", '"deny"' in out, out)
    out = merge("Add a Claude Code plugin", "Adds the parser.\n\nCo-Authored-By: Jane Doe <jane@example.com>\n")
    check("the merge guard allows the pull request once the line is removed", out.strip() == "", out)
    (repo / ".nonslop.toml").write_text(CONFIG + OPT_OUT, encoding="utf-8")
    out = merge("Add the parser", body)
    check("with no_attribution = false the merge guard allows the line", out.strip() == "", out)
    (repo / ".nonslop.toml").write_text(CONFIG + "[rules]\nno_attribution = 1\n", encoding="utf-8")
    out = merge("Add the parser", "Adds the parser.")
    check("a no_attribution that is not a boolean is refused naming the key",
          '"deny"' in out and "[rules].no_attribution must be true or false" in out, out)


def body(work: Path) -> None:
    matching()
    verify(work)
    merge_guard(work)


if __name__ == "__main__":
    sys.exit(run("test-attribution-", body, lambda: (passed, failed)))
