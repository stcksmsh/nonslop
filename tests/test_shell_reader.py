"""The one shell reader both hooks use (shellcmd.commands): a command behind any wrapper it knows is judged by
the guard and by slopstop alike, and a word that nothing runs, or another part's links, refuses nothing.
"""
import sys
import time
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import check, make_repo

sys.path[:0] = [str(PLUGIN / "scripts"), str(PLUGIN / "tools" / "slopstop")]
import guard
import slop

SH = guard.SH
GUARD_REFUSES = "git push --force origin claude/m"
SLOP_REFUSES = "git commit --no-verify -m x"
SHELLS = ("bash", "sh", "zsh", "dash", "ksh", "fish")
BUSYBOX = ("sh", "ash", "hush")
# each shell keyword with a command it may stand in front of, and the words that have words of their own
KEYWORDS = {
    "if": "if {}; then true; fi", "then": "if true; then {}; fi", "elif": "if false; then true; elif {}; then true; fi",
    "else": "if false; then true; else {}; fi", "fi": "if true; then true; fi; {}", "while": "while {}; do true; done",
    "until": "until {}; do true; done", "do": "while true; do {}; done", "done": "while false; do true; done; {}",
    "esac": "case a in b) true ;; esac; {}", "{": "{{ {}; }}", "}": "{{ true; }}; {}", "!": "! {}",
    "coproc": "coproc {}", "time": "time {}"}
HEADS = {"for": "for i in 1; do {}; done", "select": "select i in 1; do {}; done", "case": "case a in\na)\n{} ;; esac",
         "function": "function f {{ {}; }}; f"}
RUNNERS = {("uv", "run"): "uv run {}", ("npx", ""): "npx {}", ("npm", "exec"): "npm exec -- {}",
           ("pnpm", "exec"): "pnpm exec {}", ("pnpm", "dlx"): "pnpm dlx {}", ("yarn", "exec"): "yarn exec {}"}
FORMS = [*(f'{shell} -c "{{}}"' for shell in SHELLS), *(f"{shell} <<'E'\n{{}}\nE" for shell in SHELLS),
         *(f'busybox {shell} -c "{{}}"' for shell in BUSYBOX), *KEYWORDS.values(), *HEADS.values(), *RUNNERS.values(),
         "cat <<'E' | bash\n{}\nE", "bash <<E\n$({})\nE", "uv run bash <<'E'\n{}\nE", "if true; then npx {}; fi",
         "npx -c '{}'", "uv run --with x {}", "coproc N {{ {}; }}",
         # an option the reader does not know may take a value or not: both readings are judged
         "uv run --new-option {}", "uv run --new-option value {}"]


def judge(where: Path, command: str, agent: str = "") -> str:
    """The guard's verdict as "rule: reason"; "" when it allows the command."""
    payload = {"cwd": str(where), "session_id": "t", "tool_name": "Bash", "tool_input": {"command": command}}
    hit = guard.Guard({**payload, "agent_id": agent} if agent else payload, *guard.load_config(where)).verdict()
    return ": ".join(hit) if hit else ""


def test_one_table(repo: Path) -> None:
    """Every wrapped form, through both hooks."""
    cfg = slop.load_config(repo)
    for form in FORMS:
        hit = judge(repo, form.format(GUARD_REFUSES))
        check(f"guard refuses a force push in `{form}`", hit.startswith("destructive-git"), hit)
        found = slop.bash_verdict(form.format(SLOP_REFUSES), repo, cfg)
        check(f"slopstop refuses --no-verify in `{form}`", bool(found) and found[0] == "gate-bypass", found)
        plain = "git status --short"
        check(f"both hooks allow a plain call in `{form}`",
              judge(repo, form.format(plain)) == "" and not slop.bash_verdict(form.format(plain), repo, cfg))
    for name, mine in [("SHELLS", SHELLS), ("BUSYBOX_SHELLS", BUSYBOX), ("KEYWORDS", KEYWORDS), ("HEADS", HEADS),
                       ("RUNNERS", RUNNERS)]:
        check(f"the table above has every entry of the reader's {name}", set(getattr(SH, name, ())) == set(mine))
        for module in (guard, slop):
            check(f"{module.__name__}.py has no {name} of its own", not hasattr(module, name))
    check("guard.py has no other list of keywords or runner options", not any(
        hasattr(guard, name) for name in ("LEADING", "RUNNER_FLAGS", "RUNNER_SHELL", "WRAPPERS")))
    for command in ("", " ", "# only a comment", "echo 'unclosed", 'echo "unclosed; git push --force'):
        check(f"both hooks allow `{command}`", judge(repo, command) == "" and not slop.bash_verdict(command, repo, cfg))
    check("slopstop still refuses --no-verify before an unclosed quote",
          bool(slop.bash_verdict("git commit --no-verify -m 'x", repo, cfg)))


def test_limits(repo: Path) -> None:
    """The reader's caps hold for both hooks: one that cannot finish refuses."""
    deep = "true"
    for i in range(SH.MAX_DEPTH + 2):
        deep = f"bash <<'E{i}'\n{deep}\nE{i}"
    check("guard refuses scripts nested past the reader's depth", judge(repo, deep).startswith("guard-timeout"))
    found = slop.bash_verdict(deep, repo, slop.load_config(repo))
    check("slopstop refuses scripts nested past the reader's depth", bool(found) and "nests too deeply" in found[2], found)
    try:
        SH.commands("true", time.monotonic() - 1)
        raised = False
    except SH.OutOfTime:
        raised = True
    check("the reader stops at its deadline", raised)


def test_mentions(repo: Path) -> None:
    """A subagent's command that only mentions nonslop runs; a call of it is judged as before."""
    cli = repo / "plugin" / "cli" / "nonslop"
    cli.parent.mkdir(parents=True)
    cli.write_text("x\n", encoding="utf-8")
    body = "<<'E'\nnonslop slice new\nE\n"
    for command in ["sed -n 1,20p plugin/cli/nonslop", "sed -n 1,20p plugin/cli/nonslop | head; python3 t.py",
                    *(f"{prog} plugin/cli/nonslop; python3 t.py" for prog in ("cat", "head -3", "tail -3", "wc -l")),
                    "diff plugin/cli/nonslop x; python3 t.py", "sed -n 1,5p /srv/nonslop/README.md; python3 t.py",
                    "python3 t.py /srv/nonslop", "python3 t.py; ls /srv/nonslop", "test -d /srv/nonslop && make",
                    "echo nonslop:builder; python3 t.py", "python3 t.py --agent nonslop:reviewer",
                    "git add src/a.py && git commit -m 'nonslop:builder x'",
                    "cat > t.py <<'E'\nP = 'x/nonslop'\nE\npython3 t.py", "python3 - <<'E'\nP = 'x/nonslop'\nE",
                    f"cat > n.md {body}python3 t.py"]:
        hit = judge(repo, command, "a1")
        check(f"guard allows a subagent `{command}`", hit == "", hit)
    for command in ["sed -i s/a/b/ plugin/cli/nonslop", "sed -n -i 1,2p plugin/cli/nonslop",
                    "sed -n '1,2w x' plugin/cli/nonslop", "nonslop:x; python3 t.py", "xargs /srv/nonslop < f",
                    "parallel /srv/nonslop", "echo /srv/nonslop slice new | sh", "python3 -m x /srv/nonslop",
                    f"cat > s.sh {body}sh s.sh", f"cat > s.md {body}. s.md", f"cat > s.md {body}python3 s.md",
                    f"cat > s.sh {body}chmod +x s.sh && ./s.sh", "cat <<'E' | sh\nnonslop slice new\nE", "bash <<'E'\n/srv/nonslop status\nE",
                    "python3 - <<'E'\nrun(['nonslop', 'slice', 'close', 'x'])\nE",
                    "python3 - <<'E'\nrun(['/srv/nonslop', 'slice', 'close', 'x'])\nE",
                    "python3 - <<'E'\nrun(['plugin/cli/nonslop', 'status'])\nE",
                    "python3 - <<E\nx/nonslop $(nonslop slice new)\nE",
                    *(form.format("nonslop slice new b.md") for form in FORMS)]:
        hit = judge(repo, command, "a1")
        check(f"guard refuses a subagent `{command}`", hit.startswith("slice-guard"), hit)


def test_removals(repo: Path, outside: Path) -> None:
    """A removal is refused for a link it may reach and for a substitution of its own, not for others."""
    for name in ("node_modules/.bin", ".venv/bin", "venv/bin", "pkg/node_modules", "dist/a", "out"):
        (repo / name).mkdir(parents=True)
        if name.split("/")[0] not in ("dist", "out"):
            (repo / name / "l").symlink_to(outside)
    for command in ["rm -r dist/*", "rm -rf dist/*/x", "rm -rf out/{a,b}", "cd dist && rm -rf *", "find dist/* -delete",
                    "rm -f a; echo $(date)", "echo `date`; rm -f a", "rm -f a; cat > x.py <<'E'\n`a` $(b)\nE",
                    "x=$(date) && rm -f a"]:
        hit = judge(repo, command)
        check(f"guard allows `{command}` with links only in dependency folders", hit == "", hit)
    for command in ["rm -rf node_modules/*", "rm -rf node_modules/.bin/*/x", "rm -rf .venv/*", "rm -rf venv/*",
                    "rm -rf pkg/*/x", "rm -rf */x", "rm -rf dist/$x", "rm -rf dist/$(echo x)", "rm -f dist/a$(echo b)",
                    "rm -rf dist/`echo x`", "rm -rf dist/{x,../venv/bin}/y", "rm -rf dist/*/../../venv/bin/l/x",
                    "rm -rf dist/*/$x", "rm -rf {venv/bin/l,x}/y", "cd $X && rm -rf dist",
                    'rsync -a --delete a/ "$(echo b)"', "bash -c 'rm -rf dist/$(echo x)'"]:
        hit = judge(repo, command)
        check(f"guard refuses `{command}`, which may reach a dependency folder's link",
              hit.startswith("symlink-guard"), hit)
    (repo / "dist" / "l").symlink_to(outside)
    hit = judge(repo, "rm -r dist/*")
    check("guard refuses `rm -r dist/*` with a link in dist", hit.startswith("symlink-guard") and "dist/l" in hit, hit)
    (repo / "dist" / "l").unlink()


def test_git_by_name(repo: Path) -> None:
    """A builder restores and adds files by name, not a directory or everything; a main session may."""
    tree = repo / ".claude" / "worktrees" / "agent-a1"
    t.git(repo, "worktree", "add", "-q", str(tree), "-b", "claude/names")
    (tree / "src" / "*").touch()
    refused = ["git restore src", "git restore src/", "git restore ./", "git restore ':/src'", "git restore ':(top)src'",
               "git restore ':(glob)src/**'", "git restore 'sr*'", "git restore -S -W src", "git restore --source HEAD src",
               "git restore -- src/a.py src", "git checkout -- src", "git checkout HEAD -- src", "git checkout HEAD src",
               "git checkout src", "cd src && git restore ../src", "git -C src checkout -- ../src", "uv run git restore src",
               "git add -A", "git add --all", "git add --al", "git add .", "git add ./", "git add :/", "git add -- .",
               "git add -A .", "git add *", "git stage -A", "cd src && git add -A", "cd src && git add ..", "git -C src add ."]
    for command in refused:
        hit = judge(tree, command, "a1")
        check(f"guard refuses a builder `{command}`", hit.startswith("destructive-git"), hit)
    for command in ["git restore src", "git checkout -- src", "git checkout HEAD -- src", "git add -A", "git add ."]:
        hit = judge(repo, command)
        check(f"guard allows a main session `{command}`", hit == "", hit)
    for command in ["git restore src/a.py", "git restore ':/src/a.py'", "git checkout -- src/a.py",
                    "git checkout HEAD -- src/a.py", "git checkout HEAD src/a.py", "git restore 'src/*'",
                    "git restore --staged src/a.py", "git restore --staged src", "git checkout -b src",
                    "git checkout claude/names", "git add src/a.py", "git add src", "git add -A src/a.py", "git add -u",
                    "git add -n .", "git -C src add a.py"]:
        hit = judge(tree, command, "a1")
        check(f"guard allows a builder `{command}`", hit == "", hit)
    fixture = tree / ".claude" / "tmp" / "fixture"
    (tree / ".claude" / "tmp" / "plain").mkdir(parents=True)
    new = ".claude/tmp/new"
    for command in [f"mkdir -p {new} && cd {new} && git init -q && git add -A", f"git init -q {new} && git -C {new} add -A"]:
        hit = judge(tree, command, "a1")
        check(f"guard allows a builder `{command}`, a repository of its own", hit == "", hit)
    t.git(tree, "init", "-q", str(fixture))
    for command in ["git -C .claude/tmp/fixture add -A", "cd .claude/tmp/fixture && git add -A",
                    "cd .claude/tmp/fixture && touch a && git add -A && git commit -qm x"]:
        hit = judge(tree, command, "a1")
        check(f"guard allows a builder `{command}`, a repository of its own", hit == "", hit)
    for command in ["git -C .claude/tmp/plain add -A", "cd .claude/tmp/fixture && cd ../../.. && git add -A",
                    "git init -q .claude/tmp/other; git add -A", "git -C .claude/tmp/fixture add -A; git add -A",
                    f"mkdir -p {new} && cd {new} && git init -q && git -C {tree} add -A",
                    f"mkdir -p {new} && git init -q {new} && git add -A && cd {new}", "mkdir n && cd n && git add -A"]:
        hit = judge(tree, command, "a1")
        check(f"guard refuses a builder `{command}`", hit.startswith("destructive-git"), hit)


def run_tests(work: Path):
    repo = make_repo(work)
    outside = work / "outside"
    outside.mkdir()
    test_one_table(repo)
    test_mentions(repo)
    test_git_by_name(repo)
    test_removals(repo, outside)
    test_limits(repo)


def main():
    return run("test-shell-reader-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
