"""The parts of nonslop prove that need no sandbox and no model: verdicts, targets, stacks, reports and posting.
Run: python3 tests/test_prove_parts.py
"""
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from harness import PLUGIN, run

sys.path[:0] = [str(PLUGIN / "tools" / "prove"), str(PLUGIN / "tools" / "sandbox")]
model = importlib.import_module("model")
prove_cli = importlib.import_module("prove_cli")
prove_report = importlib.import_module("prove_report")
prove_run = importlib.import_module("prove_run")
prove_stack = importlib.import_module("prove_stack")
prove_store = importlib.import_module("prove_store")
prove_target = importlib.import_module("prove_target")
passed = failed = 0

# Answers GitHub's REST calls from pull.json, keeps comments in comments.json, and writes down every call.
GH = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parent.parent
argv = sys.argv[1:]
assert argv[0] == "api", argv
argv = argv[1:]
host = argv[argv.index("--hostname") + 1] if "--hostname" in argv else "github.com"
method = argv[argv.index("-X") + 1] if "-X" in argv else "GET"
path = next(a for a in argv if a == "user" or a.startswith("repos/"))
with (here / "gh.log").open("a") as log:
    log.write(json.dumps([method, path, host]) + "\\n")
plan = json.loads((here / "pull.json").read_text())
store = here / "comments.json"
comments = json.loads(store.read_text()) if store.exists() else []
if path == "user":
    if not plan["login"]:
        sys.exit("gh: Resource not accessible by integration (HTTP 403)")
    reply = {{"login": plan["login"]}}
elif "/comments" in path and method == "GET":
    reply = [comments[:1], comments[1:]]
elif method == "POST":
    comments.append({{"id": len(comments) + 1, "body": json.load(sys.stdin)["body"],
                     "user": {{"login": plan["login"] or "github-actions[bot]", "type": "User" if plan["login"] else "Bot"}}}})
    reply = {{"html_url": f"https://x/{{len(comments)}}"}}
elif method == "PATCH":
    number = int(path.rsplit("/", 1)[1])
    comments[number - 1]["body"] = json.load(sys.stdin)["body"]
    reply = {{"html_url": f"https://x/{{number}}"}}
elif "/compare/" in path:
    reply = {{"merge_base_commit": {{"sha": plan["base"]}}}}
elif path.endswith("/pulls/7"):
    reply = {{"head": {{"sha": plan["head"]}}, "base": {{"sha": plan["base"]}}, "title": "Faster", "body": None}}
else:
    sys.exit("gh: Not Found (HTTP 404)")
store.write_text(json.dumps(comments))
print(json.dumps(reply))
"""


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {str(detail)[-2500:]}")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, capture_output=True, text=True,
                          check=True).stdout.strip()


def write(top: Path, **files: str) -> Path:
    for name, text in files.items():
        path = top / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return top


def fatal(call, *args) -> str:
    try:
        call(*args)
    except prove_store.Fatal as e:
        return str(e)
    return ""


def judging(work: Path) -> None:
    verdict = prove_run.verdict
    for name, code, output, timed_out, wanted in (
            ("a bug needs the marker and a failing exit", 1, "x\nNONSLOP-BUG: a\n", False, "bug"),
            ("the marker with exit 0 is no bug", 0, "NONSLOP-BUG: a", False, "invalid"),
            ("a crash without the marker is no bug", 1, "Traceback ...", False, "invalid"),
            ("the marker inside a line, as in a printed source, does not count", 1, "print('NONSLOP-BUG')", False, "invalid"),
            ("both markers say nothing", 1, "NONSLOP-OK\nNONSLOP-BUG", False, "invalid"),
            ("OK with a failing exit says nothing", 1, "NONSLOP-OK", False, "invalid"),
            ("Maven's label in front is accepted", 1, "[ERROR] NONSLOP-BUG: a", False, "bug"),
            ("indented under a test's name", 0, "    NONSLOP-OK 3", False, "ok"),
            ("a longer word is not the marker", 1, "NONSLOP-BUGS", False, "invalid"),
            ("time ran out", 1, "NONSLOP-BUG", True, "timeout")):
        got = verdict(code, output, timed_out)
        check(name, got == wanted, got)
    long = "a\n" * 5000 + "NONSLOP-BUG: here\n" + "b\n" * 9000
    cut = prove_run.excerpt(long, 3000)
    check("a cut output keeps the marker line", "NONSLOP-BUG: here" in cut and len(cut) < 3500, len(cut))

    tree = write(work / "tree", **{"a.py": "one\ntwo\ntwo\n"})
    (tree / "out").symlink_to(work)

    def proof(name: str = "p.py", command: tuple[str, ...] = ("python3", "p.py"), content: str = "x"):
        return prove_run.read_proof({"files": [{"path": name, "content": content}], "command": list(command)}, [tree])

    for name, (found, why), words in (
            ("a path upwards", proof("../p.py"), "not inside"), ("an absolute path", proof("/etc/p"), "not inside"),
            ("git's own directory", proof(".git/hooks/x"), "not inside"),
            ("an existing file", proof("a.py"), "only add new files"), ("no command", proof(command=()), "no command"),
            ("a huge file", proof(content="y" * 300_000), "too large"),
            ("a broken shell line", proof(command=("sh -c 'x",)), "cannot be read")):
        check(f"a proof with {name} is refused", found is None and words in why, why)
    check("a command in one string is split", proof(command=("python3 p.py",))[0].command == ["python3", "p.py"])

    def fix(file: str, old: str) -> tuple[dict, str]:
        return prove_run.apply_fix([{"file": file, "old": old, "new": "new"}], tree)

    check("a fix replaces text that is there once", fix("a.py", "one") == ({"a.py": "new\ntwo\ntwo\n"}, ""), fix("a.py", "one"))
    for name, args in (("text there twice", ("a.py", "two")), ("missing text", ("a.py", "three")), ("empty text", ("a.py", "")),
                       ("a file outside", ("../x", "a")), ("a link", ("out/x", "a"))):
        check(f"a fix with {name} is refused", fix(*args)[0] == {} and fix(*args)[1] != "", fix(*args))


def flaky(work: Path) -> None:
    """The bench with a scripted sandbox: each side's runs give the outcomes listed for it, in order."""
    def compare(name: str, **script: list[str]) -> str:
        said = {"bug": (1, "NONSLOP-BUG"), "ok": (0, "NONSLOP-OK"), "broken": (1, "ImportError")}
        queue = {side: list(turns) for side, turns in script.items()}

        def play(cmd: list[str], workdir: Path, **_options):
            code, out = said[queue[workdir.name].pop(0)]
            end = next(line for line in cmd[2].split("\n") if line.endswith(" end'")).removeprefix("echo ").strip("'")
            return SimpleNamespace(code=code, out=f"{out}\n{end}\n", err="", timed_out=False, refused_hosts=[], notes=())

        folder = work / name
        write(folder / "view", **{"head/a.py": "x\n", "base/a.py": "x\n"})
        meter = prove_store.Meter(folder, 1, None, None)
        bench = prove_run.Bench(folder, folder / "view", {"head": [], "base": []}, meter, lambda _text: None, ())
        with mock.patch.object(prove_run, "sandbox", SimpleNamespace(run=play, backend=lambda: "fake")):
            return bench.check(prove_run.Proof({"p.py": "x"}, ["python3", "p.py"]), None, []).result

    for name, head, base, wanted in (
            ("fails on new, passes on old, twice", ["bug", "bug"], ["ok", "ok"], "proven"),
            ("fails on both", ["bug"], ["bug"], "both"), ("passes on the new version", ["ok"], [], "not-shown"),
            ("new version flips", ["bug", "ok"], ["ok", "ok"], "flaky"),
            ("old version flips", ["bug", "bug"], ["ok", "bug"], "flaky"),
            ("cannot run on the old version", ["bug", "bug"], ["broken"], "not-shown")):
        got = compare(name.replace(" ", "-"), head=head, base=base)
        check(f"{wanted}: {name}", got == wanted, got)


def cut_short(work: Path) -> None:
    """A question answered only after the reader ran out of turns, asked with and without the name of its part."""
    folder = work / "cut-short"
    folder.mkdir()
    answer = model.Answer("", {"ready": True}, 0.01, 1, 1, 1, "s1")
    replies = [model.RanOut("it ran out of turns", answer), answer]
    for name, options in (("named", {"part": "the reader"}), ("unnamed", {})):
        meter = prove_store.Meter(folder, 5, None, name)
        raised = ""
        with mock.patch.object(model, "ask", side_effect=replies):
            try:
                meter.ask("reading", "Read.", cwd=work, schema={}, most=1, **options)
            except model.ModelError as e:
                raised = str(e)
        check(f"an answer that was cut short, {name}: the review is not finished", "ran out" in meter.missing(), meter.unfinished)
        check(f"and the caller {'has the answer' if options else 'gets no answer that could pass for a full one'}",
              raised == ("" if options else "it ran out of turns"), raised)


def targets(work: Path) -> None:
    repo = work / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, **{"a.py": "".join(f"line {i}\n" for i in range(30)), "gone.py": "x\n", "turns.txt": "x\n",
                   "old name.py": "same\n" * 20, "package-lock.json": "{}\n", "pic.bin": "\0\1"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "Start")
    git(repo, "checkout", "-q", "-b", "work")
    git(repo, "rm", "-q", "gone.py", "turns.txt")
    git(repo, "mv", "old name.py", "neu é.py")
    (repo / "turns.txt").symlink_to("a.py")
    write(repo, **{"a.py": "".join(f"line {i}\n" for i in range(30) if i != 3) + "last\n", "package-lock.json": "{ }\n",
                   "pic.bin": "\0\2", "z.py": "z\n"})
    git(repo, "add", "a.py", "turns.txt", "package-lock.json", "pic.bin", "z.py")
    git(repo, "commit", "-q", "-m", "Rework\n\nWhy it was done.")
    target = prove_target.find(repo, None, False)
    check("the current branch against the default one", target.label == "work against main" and target.title == "Rework"
          and "Why it was done" in target.body, target)
    check("no links lead out here", prove_target.export(target, target.head, work / "head") == [])
    files = {file.path: file for file in prove_target.changes(target)}
    check("every kind of change is seen", {name: file.status for name, file in files.items()} == {
        "a.py": "M", "gone.py": "D", "turns.txt": "T", "neu é.py": "R", "package-lock.json": "M", "pic.bin": "M", "z.py": "A"},
        {name: file.status for name, file in files.items()})
    check("a rename knows its old name", files["neu é.py"].old_path == "old name.py")
    check("lock files and binaries are not read line by line", files["package-lock.json"].generated and files["pic.bin"].generated
          and not files["a.py"].generated)
    text = files["a.py"].text
    check("lines carry the new version's numbers", "\n    30 +last" in text and "\n     4  line 4" in text and "       -line 3" in text, text)
    check("a type change does not shift the files after it", "+z" in files["z.py"].text, files["z.py"].text)

    write(repo, **{"new.py": "n\n", ".env.local": "KEY=1\n", "a.py": "changed\n"})
    before = git(repo, "status", "--porcelain")
    dirty = prove_target.find(repo, None, True)
    names = git(repo, "ls-tree", "-r", "--name-only", dirty.head).split("\n")
    check("uncommitted work is included, but files that look secret are not", "new.py" in names and ".env.local" not in names
          and any(".env.local" in note for note in dirty.notes) and git(repo, "show", f"{dirty.head}:a.py") == "changed", dirty.notes)
    check("and the index stays as it was", git(repo, "status", "--porcelain") == before)
    for wanted in ("main..work", "main...work", "work", "main.."):
        found = prove_target.find(repo, wanted, False)
        check(f"range {wanted}", found.head == target.head and found.base == target.base, found)
    for name, wanted in (("an option as a name", "--output=x..HEAD"), ("an unknown name", "nope..HEAD")):
        check(f"{name} is refused in words", "is not a branch" in fatal(prove_target.find, repo, wanted, False))
    check("a number without origin says what to give", "full address" in fatal(prove_target.find, repo, "7", False))
    check("outside a repository", "not a git repository" in fatal(prove_target.find, Path("/"), "7", False))


def pulls(work: Path) -> None:
    """A pull request read and written through a `gh` that is played."""
    home = work / "gh"
    program = home / "bin" / "gh"
    write(home, **{"bin/gh": GH.format(python=sys.executable)})
    program.chmod(0o755)
    repo = home / "github" / "owner" / "shop.git"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    write(repo, **{"a.py": "one\n"})
    git(repo, "add", "a.py")
    git(repo, "commit", "-q", "-m", "Start")
    base = git(repo, "rev-parse", "HEAD")
    write(repo, **{"a.py": "two\n"})
    git(repo, "commit", "-q", "-a", "-m", "Faster")
    head = git(repo, "rev-parse", "HEAD")
    config = home / "gitconfig"
    config.write_text(f'[url "file://{home}/github/"]\n\tinsteadOf = https://github.com/\n[uploadpack]\n\tallowAnySHA1InWant = true\n')
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")

    def plan(login: str | None) -> None:
        (home / "pull.json").write_text(json.dumps({"login": login, "base": base, "head": head}))

    kept = dict(os.environ)
    os.environ |= {"PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": str(config),
                   "XDG_CACHE_HOME": str(home / "cache")}
    try:
        plan("me")
        target = prove_target.find(work, "https://github.com/owner/shop/pull/7/files", False)
        check("a pull request's address gives its two versions", (target.base, target.head) == (base, head)
              and target.title == "Faster" and target.body == "", target)
        check("its files are fetched", prove_target.git(["show", f"{head}:a.py"], target.repo) == "two\n")
        check("owner/repo#number is the same one", prove_target.find(work, "owner/shop#7", False).key == target.key)
        said = fatal(prove_target.find, work, "owner/shop#8", False)
        check("a missing pull request is said with what to check", "GitHub has no owner/shop/pulls/8" in said and "gh auth status" in said, said)

        mark = prove_report.MARK
        comments = home / "comments.json"
        others = [{"id": 1, "body": f"{mark}\nnot yours", "user": {"login": "them", "type": "User"}},
                  {"id": 2, "body": "hello", "user": {"login": "me", "type": "User"}}]
        comments.write_text(json.dumps(others))
        half = f"{mark}\n{prove_report.UNFINISHED} x"
        start = prove_report.post(target, half)
        first = prove_report.post(target, f"{mark}\nfirst")
        kept_out = prove_report.post(target, half)
        check("a finished review replaces a partial one, never the other way round", start == first == "https://x/3" and kept_out == ""
              and json.loads(comments.read_text())[2]["body"] == f"{mark}\nfirst", (start, first, kept_out))
        second = prove_report.post(target, f"{mark}\nsecond")
        now = json.loads(comments.read_text())
        check("a second review replaces the first, and nobody else's comment", first == second == "https://x/3" and len(now) == 3
              and now[2]["body"] == f"{mark}\nsecond" and now[:2] == others, now)
        plan(None)
        comments.write_text("[]")
        prove_report.post(target, f"{mark}\nbot one")
        prove_report.post(target, f"{mark}\nbot two")
        now = json.loads(comments.read_text())
        check("it works with a workflow's login too", len(now) == 1 and now[0]["body"].endswith("bot two"), now)
        stopping(target, comments)
        calls = [json.loads(line) for line in (home / "gh.log").read_text().splitlines()]
        check("reading a pull request writes nothing", all(call[0] == "GET" for call in calls[:6]), calls)
    finally:
        os.environ.clear()
        os.environ.update(kept)


def stopping(target: Any, comments: Path) -> None:
    """The whole command with --post, its review played, on a pull request without a comment of ours."""
    for name, why, code, posted in (("a review stopped with Ctrl-C is not posted", "it was stopped", 130, 0),
                                    ("one that ran into a limit is, when nothing better is there", "the spending limit", 1, 1),
                                    ("and so is a finished one", "", 0, 1)):
        comments.write_text("[]")
        made = report([]) | {"complete": not why, "stopped": why}
        with mock.patch.object(prove_cli, "review", lambda *_args, made=made: made), mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            got = prove_cli.cmd_prove(["https://github.com/owner/shop/pull/7", "--post", "--fresh"])
        there = json.loads(comments.read_text())
        check(name, got == code and len(there) == posted and target.pull["number"] == 7, (got, there))


def stacks(work: Path) -> None:
    def scripts(name: str, changed: str, **files: str) -> tuple[list, str]:
        found, _ = prove_stack.detect(write(work / "stacks" / name, **files | {changed: ""}), [changed])
        return found, "\n".join(step.script for stack in found for step in stack.steps)

    for name, changed, files, language, words in (
            ("pip", "a.py", {"requirements.txt": "x"}, "Python", "-r requirements.txt"),
            ("groups", "a.py", {"pyproject.toml": '[project]\nname="a"\n[dependency-groups]\ntest=["pytest-x>1"]\n'}, "Python", "pytest-x>1"),
            ("poetry", "a.py", {"pyproject.toml": '[tool.poetry.group.dev.dependencies]\nfoo="^1.2"\n'}, "Python", "foo>=1.2,<2"),
            ("npm", "a.js", {"package.json": "{}", "package-lock.json": "{}"}, "JavaScript", "npm ci"),
            ("pnpm", "a.ts", {"package.json": "{}", "pnpm-lock.yaml": "lockfileVersion: '6.0'"}, "JavaScript", "pnpm@8"),
            ("yarn4", "a.ts", {"package.json": '{"packageManager":"yarn@4.1.0"}', "yarn.lock": ""}, "JavaScript", "corepack"),
            ("bun", "a.ts", {"package.json": "{}", "bun.lock": ""}, "JavaScript", "bun install"),
            ("go", "a.go", {"go.mod": "go 1.23"}, "Go", "go mod download"),
            ("rust", "src/a.rs", {"Cargo.toml": ""}, "Rust", "cargo fetch"),
            ("maven", "src/A.java", {"pom.xml": ""}, "Java", "settings.xml"),
            ("gradle", "src/A.kt", {"build.gradle.kts": "", "gradlew": ""}, "Java", "./gradlew"),
            ("ruby", "a.rb", {"gems.rb": ""}, "Ruby", "bundle install"),
            ("php", "a.php", {"composer.json": "{}"}, "PHP", "composer install")):
        found, script = scripts(name, changed, **files)
        check(f"{name} is recognised", [stack.language for stack in found] == [language] and words in script, (found, script))
        broken = subprocess.run(["sh", "-n", "-c", script], capture_output=True, text=True, check=False)
        check(f"{name}: the script is valid shell", broken.returncode == 0, broken.stderr)
    found, _ = scripts("mono", "packages/a/src/x.ts", **{"package.json": "{}", "pnpm-lock.yaml": "", "packages/a/package.json": "{}"})
    check("a workspace is installed at its top", [stack.root for stack in found] == ["."], found)
    found, script = scripts("spaced", "my app; touch x/a.go", **{"my app; touch x/go.mod": "go 1.23"})
    check("a hostile directory name is quoted", "cd 'my app; touch x' ||" in script, script)
    found, _ = scripts("broken", "a.py", **{"pyproject.toml": "[[[", "package.json": "[1]"})
    check("broken manifests do not stop it", [stack.language for stack in found] == ["Python"], found)
    found, _ = scripts("nothing", "notes.txt")
    check("a project without a manifest installs nothing", found == [], found)


def finding(number: int, text: str) -> dict[str, Any]:
    return {"id": f"{number}", "title": f"Bug {number}", "severity": "high", "file": "a.py", "line": 1, "why": "Because.",
            "proof": {"files": {"p.py": text}, "command": ["python3", "p.py"], "output_head": "NONSLOP-BUG: x",
                      "output_base": "NONSLOP-OK: y", "status": "proven", "result": "proven", "reason": ""}}


def report(findings: list[dict]) -> dict:
    return {"target": {"label": "x", "head": "a" * 40, "pull": {}}, "complete": True, "stopped": "", "findings": findings,
            "counts": {"proven": len(findings)}, "files": 1, "added": 1, "removed": 1, "notes": [], "proof_runs": 4,
            "sandbox": "docker", "seconds": 1, "cost": {"usd": 1, "this_run_usd": 1}}


def live(page: str) -> str:
    """The Markdown without its code, which GitHub shows as it is: what is left can have an effect."""
    return re.sub(r"`[^`\n]+`", "", re.sub(r"^(`{3,})[a-zA-Z0-9]*\n.*?^\1$", "", page, flags=re.MULTILINE | re.DOTALL))


def names(work: Path) -> None:
    """Every text of a report that a project or a model can choose, with everything in it that GitHub acts on."""
    bad = "a\n\n@octocat `<img src=x> #1 ```\n</details> [y](http://z.example) .py\n@octocat"
    one = finding(1, "x")
    one.update(file=bad, title=bad, why=bad, fix=bad)
    one["proof"] |= {"files": {bad: bad, "`": "x"}, "command": ["sh", bad], "output_head": f"NONSLOP-BUG {bad}", "reason": bad}
    weak = finding(2, "x")
    weak["file"] = bad
    weak["proof"] |= {"result": "unproven", "reason": bad}
    whole = report([one, weak]) | {"complete": False, "stopped": bad, "notes": [bad], "sandbox": bad}
    whole["target"] |= {"label": bad, "pull": {"host": "github.com", "owner": "o", "repo": "r", "head": "b" * 40}}
    page = live(prove_report.markdown(whole))
    for what, words in (("mention", "@octocat"), ("HTML", "<img"), ("closing tag", "</details>\n[y]"), ("reference", "#1"),
                        ("link", "http://z")):
        check(f"no {what} from a name, a title, a reason or a note", words not in page, page[max(0, page.find(words) - 200):][:500])
    check("every fold is closed where it was opened", page.count("<details>") == page.count("</details>") == 4, page)
    shown = prove_report.terminal(whole | {"target": whole["target"] | {"label": "x\n\nNo bug was proven."}, "sandbox": "docker"}, work, 5000)
    check("a name cannot write lines of its own in the terminal", "\nNo bug was proven" not in shown and "\n@octocat" not in shown, shown)


def reports(work: Path) -> None:
    big = prove_report.markdown(report([finding(i, "é" * 9000) for i in range(6)]))
    check("a large review still fits in one comment and names every bug", len(big.encode()) <= prove_report.MOST_COMMENT
          and all(f"Bug {i}" in big for i in range(6)), len(big.encode()))
    ticks = prove_report.markdown(report([finding(1, "```\n</details> @someone")]))
    check("a proof cannot leave its code block", "````py\n```\n</details> @someone\n````" in ticks, ticks)
    prose = prove_report.prose("see http://x.y, www.x.y, @a, #1, GH-2 <b> ![p](q)\n# head\n1. one `a<b`")
    check("prose keeps words and loses effects", "http://" not in prose and "@a" not in prose and "#1" not in prose
          and "<b>" not in prose and "![" not in prose and "\n\\# head" in prose and "`a<b`" in prose, prose)
    page = prove_report.terminal(report([finding(1, "x")]) | {"findings": [finding(1, "x") | {
        "proof": finding(1, "x")["proof"] | {"output_base": "NONSLOP-OK\n\nPicked up JAVA_TOOL_OPTIONS"}}]}, work, 100)
    check("a proof that only says OK is quoted as passing", "old version: passes" in page and "JAVA_TOOL" not in page, page)


def body(work: Path) -> None:
    judging(work)
    flaky(work)
    cut_short(work)
    targets(work)
    pulls(work)
    stacks(work)
    reports(work)
    names(work)


if __name__ == "__main__":
    sys.exit(run("prove-parts-", body, lambda: (passed, failed)))
