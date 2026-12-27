"""What the merge queue puts on the main branch: the very commit that was tested, holding only changes that are still
wanted at that moment, whatever happens meanwhile. Remotes are bare repositories on this disk, GitHub is a stand-in.
Run: python3 tests/test_queue_land.py
"""
import json
import os
import random
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, run
from queuelab import CLEAN, KEY, KEY_NAME, check, commit, git, make_repo, totals, write

import mergeq

PY = sys.executable
CLI = str(PLUGIN / "tools" / "queue" / "queue_cli.py")
NAMED = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
CHECK = "test ! -e bad && ! { test -e left && test -e right; }"
RESULT = "nonslop-queue/main"
# Answers `gh api PATH` from a file, without its query and for one page.
GH = """import json, os, sys
path = sys.argv[2]
found = json.load(open(os.environ["GH_ANSWERS"]))[path.split("?")[0].split("/", 3)[3]]
print(json.dumps([] if isinstance(found, list) and "page=" in path and not path.endswith("page=1") else found))
"""
# Does what git does, and kills the queue that called it at call number KILL_AT, before it or after it.
GIT = """#!/bin/sh
if tr '\\\\0' ' ' < /proc/$PPID/cmdline | grep -q queue_cli; then
  number=$(($(cat "$KILL_COUNT") + 1))
  echo $number > "$KILL_COUNT"
  if [ "$number$KILL_WHEN" = "${KILL_AT}before" ]; then kill -9 $PPID; exit 1; fi
  REAL "$@"
  code=$?
  if [ "$number$KILL_WHEN" = "${KILL_AT}after" ]; then kill -9 $PPID; fi
  exit $code
fi
exec REAL "$@"
"""


class Lab:
    """A repository with an origin on this disk, or none, and a log of the commits that passed."""

    def __init__(self, work: Path, name: str, branches: dict[str, dict[str, str]], origin: bool = True) -> None:
        self.work = work / name
        self.repo = make_repo(self.work / "repo", {"base.txt": "".join(f"{number}\n" for number in range(20))})
        self.passed, self.origin = self.work / "passed", self.work / "origin.git" if origin else None
        self.passed.write_text("")
        self.env: dict[str, str] = {}
        if self.origin:
            git(self.work, "init", "-q", "--bare", "-b", "main", str(self.origin))
            git(self.repo, "remote", "add", "origin", str(self.origin))
            git(self.repo, "push", "-q", "origin", "main")
            git(self.repo, "fetch", "-q", "origin")
        self.before = self.main()
        self.shas = {one: self.branch(one, files) for one, files in branches.items()}

    def branch(self, name: str, files: dict[str, str]) -> str:
        git(self.repo, "checkout", "-q", "-b", name, "main")
        sha = commit(self.repo, files, f"add {name}")
        git(self.repo, "checkout", "-q", "main")
        return sha

    def cli(self, *args: str, repo: Path | None = None, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([PY, CLI, *args], capture_output=True, text=True, check=False, **self.how(repo, env))

    def how(self, repo: Path | None = None, env: dict[str, str] | None = None) -> dict:
        clean = {name: value for name, value in CLEAN.items() if name != "CLAUDECODE"}
        return {"cwd": repo or self.repo, "env": {**clean, **NAMED, KEY_NAME: KEY, **self.env, **(env or {})}}

    def test(self, meanwhile: str = "") -> str:
        """A test command that notes each commit that passes. `meanwhile` is done once, during the first test."""
        flag = shlex.quote(str(self.work / "flag"))
        once = f"{{ test -e {flag} || {{ touch {flag}; ( {meanwhile} ) >&2; }}; }} && " if meanwhile else ""
        return f"{once}{CHECK} && git rev-parse HEAD >> {shlex.quote(str(self.passed))}"

    def run(self, *args: str, meanwhile: str = "", **env: str) -> subprocess.CompletedProcess:
        return self.cli("run", "--cmd", self.test(meanwhile), *args, **env)

    def main(self) -> str:
        return git(self.origin or self.repo, "rev-parse", "main")

    def tested(self) -> set[str]:
        return set(self.passed.read_text().split())

    def has(self, *files: str) -> bool:
        """Whether the main branch has all of these files."""
        return set(files) <= set(git(self.origin or self.repo, "ls-tree", "-r", "--name-only", "main").split("\n"))

    def queued(self) -> dict[str, str]:
        return {item["name"]: item["aside"] or item["flaky"] for item in json.loads(self.cli("list", "--json").stdout)}

    def leftovers(self) -> list[str]:
        trees = git(self.repo, "worktree", "list", "--porcelain").count("worktree ")
        return [f"{trees} worktrees"] * (trees > 1) + [str(path) for path in mergeq.outside(self.repo, "queue").iterdir()]


def both(done: subprocess.CompletedProcess) -> str:
    return done.stdout + done.stderr


def the_tested_commit(work: Path) -> None:
    for method in ("merge", "squash"):
        for origin in (True, False):
            lab = Lab(work, f"same-{method}-{origin}", {"one": {"x": ""}, "two": {"bad": ""}, "three": {"y": ""}}, origin)
            lab.cli("add", "one", "two", "three")
            done = lab.run("--merge", "--method", method)
            check(f"{method}, {'with' if origin else 'without'} an origin: the main branch is the tested commit itself",
                  lab.main() in lab.tested() and lab.has("x", "y") and not lab.has("bad"), (both(done), lab.main(), lab.tested()))
    lab = Lab(work, "author", {})
    git(lab.repo, "checkout", "-q", "-b", "one")
    write(lab.repo, {"x": ""})
    git(lab.repo, "add", "x")
    git(lab.repo, "commit", "-q", "-m", "theirs", "--author", "Ann <ann@example.com>")
    git(lab.repo, "checkout", "-q", "main")
    lab.cli("add", "one")
    lab.run("--merge", "--method", "squash")
    found = git(lab.origin, "log", "-1", "--format=%an <%ae> %P", "main")
    check("a squashed change keeps its author", found == f"Ann <ann@example.com> {lab.before}", found)


def meanwhile(work: Path) -> None:
    """Things that happen while the changes are tested."""
    names = {"one": {"x": ""}, "two": {"y": ""}}
    queue = f"{shlex.quote(PY)} {shlex.quote(CLI)}"
    for number, (what, event, said) in enumerate((
            ("taken out of the queue", f"cd REPO && {queue} remove two", ""),
            ("whose branch was deleted", "git -C REPO update-ref -d refs/heads/two", "does not exist any more"),
            ("whose branch got new commits", "git -C REPO update-ref refs/heads/two main~0", "new commits"))):
        for merge in (["--merge"], []):
            lab = Lab(work, f"meanwhile-{number}{len(merge)}", names)
            lab.cli("add", "one", "two")
            done = lab.run(*merge, meanwhile=event.replace("REPO", shlex.quote(str(lab.repo))))
            left = lab.queued()
            result = lab.main() if merge else git(lab.repo, "rev-parse", RESULT)
            files = git(lab.repo, "ls-tree", "--name-only", result).split()
            check(f"a change {what} during the run is not {'merged' if merge else 'reported as ready'}, and the other is",
                  "x" in files and "y" not in files and result in lab.tested() and said in left.get("two", "")
                  and ("two" in left) is bool(said), (both(done), files, left))
    lab = Lab(work, "gone", names)
    lab.cli("add", "one", "two")
    git(lab.repo, "update-ref", "-d", "refs/heads/two")
    lab.run("--merge")
    check("a branch deleted before the run is set aside", lab.has("x") and not lab.has("y")
          and "does not exist" in lab.queued()["two"], lab.queued())

    lab = Lab(work, "remote-only", {"one": {"x": ""}})
    git(lab.repo, "push", "-q", "origin", "one")
    git(lab.repo, "update-ref", "-d", "refs/heads/one")
    done = lab.cli("add", "one")
    git(lab.origin, "update-ref", "-d", "refs/heads/one")
    found = lab.run("--merge")
    check("a branch that is only on origin is asked for there, not taken from the last fetch", done.returncode == 0
          and lab.main() == lab.before and "does not exist" in lab.queued()["one"], both(done) + both(found))

    lab = Lab(work, "other-base", {"one": {"x": ""}})
    git(lab.repo, "push", "-q", "origin", "main:refs/heads/next")
    git(lab.repo, "fetch", "-q", "origin")
    lab.cli("add", "one", "--base", "next")
    lab.run("--merge", "--base", "main")
    check("a change added for another branch is not merged into this one", lab.main() == lab.before and "one" in lab.queued())


def the_result_branch(work: Path) -> None:
    for number, (when, early) in enumerate((("before", True), ("during", False))):
        lab = Lab(work, f"kept-{number}", {"one": {"x": ""}, "two": {"y": ""}, "review": {"z": ""}})
        lab.cli("add", "one")
        lab.run()
        first = git(lab.repo, "rev-parse", RESULT)
        lab.cli("add", "two")
        theirs = lab.shas["review"]
        put = f"git -C {shlex.quote(str(lab.repo))} update-ref refs/heads/{RESULT} {theirs}"
        if early:
            git(lab.repo, "update-ref", f"refs/heads/{RESULT}", theirs)
        done = lab.run("--merge", meanwhile="" if early else put)
        check(f"a commit that somebody else puts on the result branch {when} the run stays there", first != theirs
              and git(lab.repo, "rev-parse", RESULT) == theirs and done.returncode == 1 and "did not put that there" in done.stderr
              and lab.main() == lab.before and (early is (len(lab.tested()) == 1)), both(done))
    line = next(line for line in done.stderr.splitlines() if line.startswith("  git branch"))
    subprocess.run(["sh", "-c", line], cwd=lab.repo, check=True, env=CLEAN)
    done = lab.run("--merge")
    check("the suggested command makes way for the queue", lab.main() in lab.tested() and lab.has("x", "y"), both(done))
    lab = Lab(work, "pointer", {"one": {"x": ""}})
    git(lab.repo, "symbolic-ref", f"refs/heads/{RESULT}", "refs/heads/one")
    lab.cli("add", "one")
    done = lab.run()
    check("a result branch that points at another branch does not move that one", git(lab.repo, "rev-parse", "one") == lab.shas["one"],
          both(done))


def flaky(work: Path) -> None:
    def failing_once(lab: Lab, file: str) -> str:
        flag = shlex.quote(str(lab.work / "failed"))
        return f"{lab.test()} && {{ test ! -e {file} || test -e {flag} || {{ touch {flag}; false; }}; }}"
    lab = Lab(work, "flaky", {"one": {"x": ""}, "two": {"y": ""}})
    lab.cli("add", "two")
    done = lab.cli("run", "--merge", "--cmd", failing_once(lab, "y"))
    check("a change that fails once and then passes is neither blamed nor merged", done.returncode == 1 and lab.main() == lab.before
          and "still waiting: two" in done.stdout and "flaky, not decided" in lab.queued()["two"], both(done))
    done = lab.run("--merge")
    check("and it is tested again in the next run", done.returncode == 0 and lab.has("y") and lab.main() in lab.tested(), both(done))
    lab = Lab(work, "flaky-main", {"one": {"x": ""}, "two": {"bad": ""}})
    lab.cli("add", "one", "two")
    flag = shlex.quote(str(lab.work / "failed"))
    done = lab.cli("run", "--merge", "--cmd", f"{CHECK} && {{ test -e x || test -e {flag} || {{ touch {flag}; false; }}; }}")
    check("a main branch that fails only sometimes decides nothing", done.returncode == 1 and "only sometimes" in done.stdout
          and lab.main() == lab.before and lab.queued() == {"one": "", "two": ""}, both(done))


def out_of_the_checkout(work: Path) -> None:
    lab = Lab(work, "upwards", {"one": {"x": ""}})
    write(lab.repo, {".claude/tmp/node_modules/dep": "", "node_modules/dep": ""})
    lab.cli("add", "one")
    look = 'here=$PWD; while [ "$here" != / ]; do test ! -e "$here/node_modules/dep" || exit 1; here=$(dirname "$here"); done'
    done = lab.cli("run", "--cmd", look)
    check("a test cannot find the checkout's own dependencies in a folder above it", done.returncode == 0, both(done))
    place = mergeq.outside(lab.repo, "queue")
    check("the folder for worktrees is private", place.stat().st_mode & 0o777 == 0o700)
    place.chmod(0o755)
    done = lab.cli("run", "--cmd", CHECK)
    check("one that others can open is not used", done.returncode == 1 and "not a private folder" in done.stderr, both(done))
    place.chmod(0o700)


def pasted(work: Path) -> None:
    """What is suggested must reach the program as it was meant, also with names that a shell would act on."""
    name = "x$(touch${IFS}PWNED)"
    lab = Lab(work, "paste", {name: {"x": ""}})
    git(lab.repo, "push", "-q", "origin", f"main:refs/heads/{name}-base")
    git(lab.repo, "fetch", "-q", "origin")
    words = ["--cmd", "test \"$(echo a b)\" = 'a b'", "--base", f"{name}-base"]
    lab.cli("add", name, "--base", f"{name}-base")
    commands = [line.strip() for text in (lab.cli("run", *words).stdout, lab.cli("run", "--merge", *words, CLAUDECODE="1").stderr)
                for line in text.splitlines() if line.startswith(("  git ", "  nonslop "))]
    seen = [subprocess.run(["sh", "-c", f"printf '%s\\n' {line}"], cwd=lab.repo, capture_output=True, text=True, check=True,
                           env=CLEAN).stdout.splitlines() for line in commands]
    commit_ = git(lab.repo, "rev-parse", f"nonslop-queue/{name}-base")
    want = [["git", "push", "origin", f"{commit_}:refs/heads/{name}-base"], ["nonslop", "queue", "run", *words, "--merge"],
            ["nonslop", "queue", "run", "--merge", *words]]
    check("suggested commands survive a shell word for word", seen == want and not list(lab.repo.glob("PWNED*")), (seen, want))


def on_github(work: Path) -> None:
    lab = Lab(work, "hub", {"b1": {"x": ""}, "b2": {"y": ""}, "plain": {"z": ""}})
    tools = lab.work / "bin"
    write(tools, {"gh.py": GH, "gh": f"#!/bin/sh\nexec {shlex.quote(PY)} {shlex.quote(str(tools / 'gh.py'))} \"$@\"\n"})
    (tools / "gh").chmod(0o755)
    answers = lab.work / "answers.json"
    lab.env = {"PATH": f"{tools}:{CLEAN['PATH']}", "GH_ANSWERS": str(answers)}

    def say(state: str) -> dict:
        found: dict[str, object] = {}
        for number in (1, 2):
            sha = lab.shas[f"b{number}"]
            found[f"pulls/{number}"] = {"state": "open", "title": f"Change {number}", "head": {"sha": sha, "ref": f"b{number}"},
                                        "base": {"ref": "main"}}
            found[f"pulls/{number}/reviews"] = [{"state": "APPROVED", "commit_id": sha, "user": {"login": "ann"},
                                                 "author_association": "MEMBER"}]
        if state == "withdrawn":
            found["pulls/2/reviews"][0]["state"] = "DISMISSED"
        return found

    log = lab.work / "pushes"
    write(lab.origin, {"hooks/post-receive": f"#!/bin/sh\ncat >> {shlex.quote(str(log))}\n"})
    (lab.origin / "hooks/post-receive").chmod(0o755)
    write(lab.work, {"answers.json": json.dumps(say("")), "withdrawn.json": json.dumps(say("withdrawn"))})
    lab.cli("add", "1", "2", "plain")
    swap = f"cp {shlex.quote(str(lab.work / 'withdrawn.json'))} {shlex.quote(str(answers))}"
    done = lab.run("--merge", "--method", "squash", meanwhile=swap)
    check("a pull request whose approval is withdrawn during the run is not merged", lab.has("x", "z") and not lab.has("y")
          and "no approval" in lab.queued().get("#2", ""), (both(done), lab.queued()))
    pushes = log.read_text().splitlines()
    check("squashed pull requests and branches arrive in one push, as the commit that was tested", len(pushes) == 1
          and lab.main() in lab.tested() and "gh pr close 1" in done.stdout, (pushes, both(done)))

    before = lab.main()
    for name, file in (("ci", ".github/workflows/x.yml"), ("rules", ".nonslop.toml")):
        lab.branch(name, {file: ""})
        lab.cli("add", name)
    done = lab.cli("run", "--ci", "--merge")
    check("--ci does not take a change to what CI runs or to nonslop's settings: it would choose its own judge",
          all(word in lab.queued().get(name, "") for name, word in (("ci", ".github/workflows/x.yml"), ("rules", ".nonslop.toml")))
          and lab.main() == before and len(log.read_text().splitlines()) == 1, (both(done), lab.queued()))


def the_policy(work: Path) -> None:
    lab = Lab(work, "policy", {"breaks": {"x": ""}})
    strict = '[commands]\ncheck = "test ! -e x"\n[verify]\nrun = ["check"]\n'
    commit(lab.repo, {".nonslop.toml": strict})
    git(lab.repo, "push", "-q", "origin", "main")
    before = lab.main()
    commit(lab.repo, {".nonslop.toml": strict.replace("test ! -e x", "true")})
    lab.cli("add", "breaks")
    done = lab.cli("run", "--merge")
    check("with an origin its main branch says what is tested, not the local one", lab.main() == before
          and "'check'" in lab.queued().get("breaks", ""), (both(done), lab.queued()))


def two_at_once(work: Path) -> None:
    lab = Lab(work, "twice", {"one": {"x": ""}, "two": {"y": ""}})
    lab.cli("add", "one", "two")
    slow = f"sleep 1 && {lab.test()}"
    started = [subprocess.Popen([PY, CLI, "run", "--merge", "--cmd", slow], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, **lab.how()) for _ in range(2)]
    said = [one.communicate()[0] for one in started]
    check("of two runs in one repository one works and the other is told so", sorted(one.returncode for one in started) == [0, 1]
          and any("is at work" in text for text in said) and lab.main() in lab.tested() and lab.has("x", "y"), said)

    lab = Lab(work, "clones", {"one": {"x": ""}, "two": {"y": ""}})
    git(lab.repo, "push", "-q", "origin", "two")
    other = lab.work / "clone"
    git(lab.work, "clone", "-q", str(lab.origin), str(other))
    lab.cli("add", "one")
    lab.cli("add", "two", repo=other)
    slow = f"sleep 1 && {lab.test()}"
    started = [subprocess.Popen([PY, CLI, "run", "--merge", "--cmd", slow], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, **lab.how(repo)) for repo in (lab.repo, other)]
    said = [one.communicate()[0] for one in started]
    check("two clones that merge at the same time both arrive, the second tested on top of the first", lab.has("x", "y")
          and lab.main() in lab.tested() and [one.returncode for one in started] == [0, 0], said)


def killed(work: Path) -> None:
    """Kills a merging run before and after every git command that it gives, and looks what the next run makes of it."""
    lab = Lab(work, "killed", {"one": {"x": ""}, "two": {"bad": ""}})
    tools, count = lab.work / "bin", lab.work / "count"
    write(tools, {"git": GIT.replace("REAL", str(shutil.which("git")))})
    (tools / "git").chmod(0o755)
    path = {"PATH": f"{tools}:{CLEAN['PATH']}", "KILL_COUNT": str(count)}
    trouble, steps, at = [], 0, 0
    while True:
        at += 1
        alive = 0
        for when in ("before", "after"):
            method = ("merge", "squash")[at % 2]
            one = Lab(work, f"killed-{at}-{when}", {"one": {"x": ""}, "two": {"bad": ""}})
            one.cli("add", "one", "two")
            count.write_text("0")
            done = one.run("--merge", "--method", method, **path, KILL_AT=str(at), KILL_WHEN=when)
            alive += done.returncode != -9
            middle = one.main()
            again = one.run("--merge", "--method", method)
            subjects = git(one.origin, "log", "--format=%s", "main").splitlines()
            wrong = [what for what, bad in {
                "the main branch holds an untested commit": middle != one.before and middle not in one.tested(),
                "the change did not arrive": not one.has("x") or one.main() not in one.tested(),
                "it arrived twice": len([line for line in subjects if line in ("Merge one: add one", "add one (one)")]) != 1,
                "the queue is not in order": list(one.queued()) != ["two"],
                "something is left behind": one.leftovers()}.items() if bad]
            if wrong:
                trouble.append((at, when, method, wrong, both(done)[-300:], both(again)[-600:]))
            shutil.rmtree(one.work)
        steps = at
        if alive == 2:
            break
    check(f"a run killed before or after any of its {steps - 1} git commands is made good by the next one", not trouble
          and steps > 10, trouble[:3])


def generated(work: Path) -> None:
    """Random changes, with something random happening while they are tested. Always: what arrives was tested, is good,
    and holds nothing that was no longer wanted."""
    trouble, landed, events = [], 0, 0
    for seed in range(30):
        dice = random.Random(seed)
        branches: dict[str, dict[str, str]] = {}
        for number in range(dice.randint(2, 5)):
            lines = [f"{line}\n" for line in range(20)]
            lines[dice.randrange(20)] = f"changed by b{number}\n"
            extra = dice.choice(["", "", "", "bad", "left", "right"])
            branches[f"b{number}"] = {f"b{number}.txt": "", "base.txt": "".join(lines), **({extra: ""} if extra else {})}
        origin, method = dice.random() < 0.7, dice.choice(["merge", "squash"])
        lab = Lab(work, f"history-{seed}", branches, origin)
        lab.cli("add", *branches)
        victim, repo = dice.choice(list(branches)), shlex.quote(str(lab.repo))
        event = dice.choice(["", "remove", "delete", "commit", "main"])
        events += bool(event)
        mover = f"git -C {repo} commit-tree -p main -m theirs main^{{tree}}"
        done = lab.run("--merge", "--method", method, meanwhile={
            "": "", "remove": f"cd {repo} && {shlex.quote(PY)} {shlex.quote(CLI)} remove {victim}",
            "delete": f"git -C {repo} update-ref -d refs/heads/{victim}",
            "commit": f"git -C {repo} update-ref refs/heads/{victim} main",
            "main": f"git -C {repo} push -q origin $({mover}):main" if origin else
                    f"git -C {repo} merge -q --ff-only $({mover})"}[event])
        now, log = lab.main(), git(lab.origin or lab.repo, "log", "--format=%s", "main").splitlines()
        moved = now != lab.before and log[0] != "theirs"
        landed += moved
        files = git(lab.origin or lab.repo, "ls-tree", "--name-only", "main").split()
        wrong = [what for what, bad in {
            "an untested commit": moved and now not in lab.tested(),
            "a failing one": "bad" in files or {"left", "right"} <= set(files),
            "one that is not wanted": event in ("remove", "delete", "commit") and f"{victim}.txt" in files,
            "somebody's commit was lost": event == "main" and "theirs" not in log,
            "an old commit was lost": git(lab.origin or lab.repo, "merge-base", lab.before, "main") != lab.before,
            "one that arrived is still queued": any(f"{name}.txt" in files for name in lab.queued()),
            "one is lost": {name for name in branches if f"{name}.txt" not in files} - set(lab.queued())
                           - ({victim} if event == "remove" else set()),
            "something is left behind": lab.leftovers(), "a crash": "Traceback" in done.stderr}.items() if bad]
        if wrong:
            trouble.append((seed, event, method, origin, wrong, both(done)[-900:]))
    check(f"30 generated histories, {events} with something happening meanwhile, {landed} landed: always the tested commit",
          not trouble and landed > 15, trouble[:3])


def body(work: Path) -> None:
    the_tested_commit(work)
    meanwhile(work)
    the_result_branch(work)
    flaky(work)
    out_of_the_checkout(work)
    pasted(work)
    on_github(work)
    the_policy(work)
    two_at_once(work)
    if os.path.isdir("/proc/self"):
        killed(work)
    generated(work)


if __name__ == "__main__":
    sys.exit(run("queue-land-", body, totals))
