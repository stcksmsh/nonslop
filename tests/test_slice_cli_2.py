"""Slice commands across a re-dispatch and under load: `slice new --force` keeps the review history,
`slice verify` waits on the machine gate and fails cleanly on a mistyped config table, and the
builder's hand-back check passes an owner-approved gate change, also before main is wired; how a brief's scope paths are
read, and the CI word of `status`. Run: python3 tests/test_slice_cli_2.py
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
slices = importlib.import_module("slices")
slice_cli = importlib.import_module("slice_cli")
gate = importlib.import_module("gate")

trust = importlib.import_module("test_verify_trust")  # check, git, the CLI runner, a wired repo
check, git, cli, CONFIG = trust.check, trust.git, trust.nonslop, trust.CONFIG
PY = sys.executable


def make_repo(work: Path, config: str | None = CONFIG) -> Path:
    work.mkdir(parents=True)
    repo = trust.make_repo(work, "repo", config)
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def brief(repo: Path, slug: str, scope: str, gate_files: str = "") -> Path:
    path = repo / ".claude" / "briefs" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {slug}\n\n## Task\nt\n\n## Branch\nclaude/{slug}\n\n## Scope\nIn: {scope}\n\n"
                    + (f"## Gate files\n{gate_files}\n\n" if gate_files else "")
                    + f"## Done means\n1. src/{slug}.py prints {slug} when run with python3\n", encoding="utf-8")
    return path


def worktree(repo: Path, slug: str) -> Path:
    tree = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"claude/{slug}", str(tree), "origin/main")
    return tree


def commit(tree: Path, path: str, text: str, push: bool = True) -> str:
    (tree / path).parent.mkdir(parents=True, exist_ok=True)
    (tree / path).write_text(text, encoding="utf-8")
    git(tree, "add", path)
    git(tree, "commit", "-qm", f"change {path}")
    if push:
        git(tree, "push", "-q", "-u", "origin", "HEAD")
    return git(tree, "rev-parse", "HEAD")


def test_redispatch_keeps_reviews(work: Path) -> None:
    repo = make_repo(work)
    first = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py")))
    check("slice new: the first dispatch is recorded", first.returncode == 0, first.stdout + first.stderr)
    tree = worktree(repo, "re")
    for n in (1, 2):
        sha = commit(tree, "src/re.py", f"print({n})\n")
        cli(repo, "slice", "review", "claude/re", "must-fix", "--sha", sha)
    config = slice_cli.load_config(repo)[0]
    slices.touch(config, repo, "claude/re", verify={"sha": sha, "ok": False, "failures": ["x"], "notes": []})
    refused = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py")))
    check("slice new without --force on the open record: refused, --force named as a re-dispatch that keeps reviews",
          refused.returncode == 1 and "--force to re-dispatch it with this brief (its reviews and must-fix count are kept)"
          in refused.stdout, refused.stdout)
    again = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py")), "--force")
    record = slices.load(config, repo, "claude/re")
    check("slice new --force, same scope: one line says the reviews and the verify result were kept",
          again.returncode == 0 and "kept 2 review(s) (2 must-fix round(s)) and the verify result" in again.stdout,
          again.stdout + again.stderr)
    check("slice new --force, same scope: must-fix count, verify and dispatch count kept",
          slices.must_fix_rounds(record) == 2 and record.get("verify", {}).get("sha") == sha
          and record.get("dispatches") == 2, record)
    again = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py, src/re_helper.py")), "--force")
    record = slices.load(config, repo, "claude/re")
    check("slice new --force, new scope: reviews and must-fix count kept, verify cleared, scope replaced",
          again.returncode == 0 and "so its verify result is cleared" in again.stdout
          and slices.must_fix_rounds(record) == 2 and "verify" not in record and record.get("dispatches") == 3
          and record.get("scope_in") == ["src/re.py", "src/re_helper.py"], (again.stdout, record))
    slices.touch(config, repo, "claude/re", verify={"sha": sha, "ok": True, "failures": [], "notes": []})
    gated = cli(repo, "slice", "new", str(brief(repo, "re", "src/re.py, src/re_helper.py", gate_files="src/re.py")), "--force")
    check("slice new --force, new gate files only: verify cleared too", "so its verify result is cleared" in gated.stdout
          and "verify" not in slices.load(config, repo, "claude/re"), gated.stdout + gated.stderr)
    sha = commit(tree, "src/re.py", "print(3)\n")
    third = cli(repo, "slice", "review", "claude/re", "must-fix", "--sha", sha)
    check("a third must-fix after the re-dispatch escalates", "ESCALATE" in third.stdout, third.stdout + third.stderr)

    fresh = cli(repo, "slice", "new", str(brief(repo, "other", "src/other.py")), "--force")
    check("slice new --force with no record for the branch: a fresh record, no kept-reviews line",
          fresh.returncode == 0 and "kept" not in fresh.stdout
          and slices.load(config, repo, "claude/other").get("reviews") == [], fresh.stdout)


def verify_in_process(repo: Path, branch: str) -> tuple[int, str]:
    out, cwd = io.StringIO(), Path.cwd()
    try:
        os.chdir(repo)
        with contextlib.redirect_stdout(out):
            code = slice_cli.cmd_verify([branch])
    finally:
        os.chdir(cwd)
    return code, out.getvalue()


def test_review_cap(work: Path) -> None:
    """The cap counts must-fix verdicts on distinct heads: default 2, `[slice] max_review_rounds` overrides, a bad value warns."""
    cases = {"default": (CONFIG, 2, False), "three": (CONFIG.replace("max_in_flight = 9", "max_in_flight = 9\nmax_review_rounds = 3"), 3, False),
             "bad": (CONFIG.replace("max_in_flight = 9", 'max_in_flight = 9\nmax_review_rounds = "x"'), 2, True)}
    for name, (config, cap, warns) in cases.items():
        repo = make_repo(work / name, config)
        cli(repo, "slice", "new", str(brief(repo, "cap", "src/cap.py")))
        tree = worktree(repo, "cap")
        outs = []
        for n in range(1, cap + 1):
            sha = commit(tree, "src/cap.py", f"print({n})\n")
            outs.append(cli(repo, "slice", "review", "claude/cap", "must-fix", "--sha", sha))
        lines = [[l for l in o.stdout.splitlines() if l.startswith("ESCALATE:")] for o in outs]
        check(f"max_review_rounds {name}: no ESCALATE before round {cap}, one on it",
              all(not l for l in lines[:-1]) and len(lines[-1]) == 1, [o.stdout for o in outs])
        check(f"max_review_rounds {name}: the bad value is reported" if warns else f"max_review_rounds {name}: no config warning",
              ("max_review_rounds must be" in outs[0].stdout) == warns, outs[0].stdout)
        if name == "default":
            text = lines[-1][0]
            status = cli(repo, "status", "--no-remote").stdout
            for what, out in (("ESCALATE", text), ("status", status)):
                check(f"{what} names both owner options",
                      "ACTION: decide claude/cap: merge now (owner merges on GitHub) + follow-up slice for the open findings, or one more round" in out, out)
            sha = commit(tree, "src/cap.py", "print(9)\n")
            clean = cli(repo, "slice", "review", "claude/cap", "clean", "--sha", sha)
            check("a clean verdict never escalates", "ESCALATE" not in clean.stdout, clean.stdout)


def test_verify_waits_on_gate(work: Path) -> None:
    repo = make_repo(work)
    cli(repo, "slice", "new", str(brief(repo, "busy", "src/busy.py")))
    commit(worktree(repo, "busy"), "src/busy.py", "print(1)\n")
    codes: list[int] = []

    def fake_evaluate(_path: Path) -> int:
        code = codes.pop(0) if codes else 1
        print("memory  ok    MemAvailable 9.0 GB (need >= 8 GB)" if code == 0 else
              "memory  FAIL  MemAvailable 1.0 GB (need >= 8 GB)")
        if code == 2:
            print("PARK    on battery 10% (below 20%): start no heavy job until on AC")
        return code

    real = gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S
    try:
        gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S = fake_evaluate, 0.01, 5
        codes[:] = [1, 1, 0]
        code, out = verify_in_process(repo, "claude/busy")
        check("verify waits on a failing machine gate, says so once, then runs the gates",
              code == 0 and not codes and out.count("waiting for the machine gate") == 1
              and "MemAvailable 1.0 GB" in out and "ok  claude/busy verified" in out, out)
        slice_cli.GATE_TIMEOUT_S = 0.05
        code, out = verify_in_process(repo, "claude/busy")
        check("verify warns once and runs the gates anyway when the gate never clears",
              code == 0 and out.count("gate still closed after") == 1
              and "(memory  FAIL  MemAvailable 1.0 GB (need >= 8 GB)); running anyway" in out
              and "ok  claude/busy verified" in out, out)
        codes[:] = [2]
        code, out = verify_in_process(repo, "claude/busy")
        check("verify on a parked gate fails with the park line and runs no gates",
              code == 1 and "FAIL machine gate: " in out and "PARK" in out and "running anyway" not in out, out)
    finally:
        gate.evaluate, slice_cli.GATE_INTERVAL_S, slice_cli.GATE_TIMEOUT_S = real
    platform = sys.platform
    try:
        sys.platform = "darwin"  # the real gate reads /proc and /sys only on Linux
        code, out = verify_in_process(repo, "claude/busy")
    finally:
        sys.platform = platform
    check("off Linux the real gate does not limit: verify runs the gates without waiting",
          code == 0 and "waiting for the machine gate" not in out and "ok  claude/busy verified" in out, out)


def test_verify_bad_table(work: Path) -> None:
    for table in ("verify", "done"):
        repo = make_repo(work / table)
        cli(repo, "slice", "new", str(brief(repo, "bad", "src/bad.py")))
        tree = worktree(repo, "bad")
        commit(tree, "src/bad.py", "print(1)\n")
        # The default branch's config judges the branch: make that one mistyped.
        (repo / ".nonslop.toml").write_text(f"{table} = 5\n" + CONFIG.split("[verify]")[0], encoding="utf-8")
        git(repo, "commit", "-qam", "mistype")
        git(repo, "push", "-q", "origin", "main")
        git(tree, "pull", "-q", "--no-rebase", "origin", "main")
        git(tree, "push", "-q", "origin", "HEAD")
        result = cli(repo, "slice", "verify", "claude/bad")
        check(f"`[{table}] = 5`: slice verify fails with config_error's message, no traceback",
              result.returncode == 1 and f"FAIL .nonslop.toml: [{table}] must be a table" in result.stdout
              and "Traceback" not in result.stderr, result.stdout + result.stderr)


def test_verify_non_ascii_scope(work: Path) -> None:
    """git quotes `é.py` as `"src/\\303\\251.py"` unless told not to; the scope check must see the real name."""
    repo = make_repo(work)
    cli(repo, "slice", "new", str(brief(repo, "uni", "src/é.py")))
    commit(worktree(repo, "uni"), "src/é.py", "print(1)\n")
    result = cli(repo, "slice", "verify", "claude/uni")
    check("slice verify: a change to src/é.py is inside a scope that names it",
          "outside the slice's scope" not in result.stdout and "ok  claude/uni verified" in result.stdout,
          result.stdout + result.stderr)


def stop(session: str, cwd: Path) -> subprocess.CompletedProcess:
    payload = {"cwd": str(cwd), "session_id": session, "hook_event_name": "SubagentStop", "agent_id": session,
               "stop_hook_active": False, "last_assistant_message": "DONE 1 abc"}
    return subprocess.run([PY, str(PLUGIN / "scripts" / "slop_stop.py")], input=json.dumps(payload),
                          capture_output=True, text=True, check=False, env={**os.environ, "SLOP_ALL": "0"})


def test_handback_approved_gate(work: Path) -> None:
    repo = make_repo(work)
    cli(repo, "slice", "new", str(brief(repo, "gates", "src/gates.py, .nonslop.toml, .github/workflows/ci.yml",
                                        gate_files=".nonslop.toml")))
    config = slice_cli.load_config(repo)[0]
    check("the record holds the brief's gate files",
          slices.load(config, repo, "claude/gates").get("gate_files") == [".nonslop.toml"])
    tree = worktree(repo, "gates")
    commit(tree, ".nonslop.toml", CONFIG + "# approved\n", push=False)

    result = stop("g1", tree)
    check("hand-back with only an approved gate change: exit 0 with the note",
          result.returncode == 0 and "owner-approved gate change: .nonslop.toml" in result.stdout,
          (result.returncode, result.stdout, result.stderr))
    commit(tree, ".github/workflows/ci.yml", "on: [push, pull_request]\n", push=False)
    result = stop("g2", tree)
    check("hand-back that also changes an unapproved gate path still blocks on it",
          result.returncode == 2 and ".github/workflows/ci.yml" in result.stderr, (result.returncode, result.stderr))

    # The approved file is the config itself: the branch's copy must not judge the rest of the branch.
    cli(repo, "slice", "new", str(brief(repo, "selfjudge", "tests/test_m.py, .nonslop.toml", gate_files=".nonslop.toml")),
        "--force")
    judged = worktree(repo, "selfjudge")
    commit(judged, ".nonslop.toml", CONFIG + "[slop]\ndisable = ['test-deleted']\n", push=False)
    git(judged, "rm", "-q", "tests/test_m.py")
    git(judged, "commit", "-qm", "drop the test")
    result = stop("g3", judged)
    check("hand-back whose approved config switches off the rule its other change breaks: origin/main's judges, blocks",
          result.returncode == 2 and "owner-approved" not in result.stdout, (result.returncode, result.stdout, result.stderr))


def test_handback_unwired_main(work: Path) -> None:
    repo = make_repo(work, None)  # main has no config yet; the checkout holds it uncommitted
    cli(repo, "slice", "new", str(brief(repo, "wire", "src/wire.py, .nonslop.toml", gate_files=".nonslop.toml")))
    tree = worktree(repo, "wire")
    commit(tree, ".nonslop.toml", CONFIG, push=False)
    result = stop("w1", tree)
    check("hand-back of the first wiring slice (main not wired) passes its approved config",
          result.returncode == 0 and "owner-approved gate change: .nonslop.toml" in result.stdout
          and "no .nonslop.toml at" not in result.stdout + result.stderr, (result.returncode, result.stdout, result.stderr))


def test_verify_notes_function_growth(work: Path) -> None:
    repo = make_repo(work)
    config = slice_cli.load_config(repo)[0]
    grown = "def one(x=0):\n    return " + " or ".join(f"x == {i}" for i in range(30)) + "\n"
    note = "note: function-growth: src/big.py:1 `one` is new with complexity 30"
    for slug, gate_files in (("big", ""), ("biggated", ".nonslop.toml")):
        cli(repo, "slice", "new", str(brief(repo, slug, "src/big.py, .nonslop.toml", gate_files=gate_files)), "--force")
        tree = worktree(repo, slug)
        if gate_files:
            commit(tree, ".nonslop.toml", CONFIG + "# approved\n", push=False)
        commit(tree, "src/big.py", grown)
        result = cli(repo, "slice", "verify", f"claude/{slug}")
        check(f"slice verify notes a far too complex function and passes ({slug})",
              result.returncode == 0 and note in result.stdout, (result.stdout, result.stderr))
        commit(tree, "stray.txt", "out of scope\n")
        result = cli(repo, "slice", "verify", f"claude/{slug}")
        check(f"and notes it when verify fails for another reason ({slug})",
              result.returncode == 1 and note in result.stdout, (result.stdout, result.stderr))
    check("the note is in the slice record",
          any("function-growth" in line for line in slices.load(config, repo, "claude/big")["verify"]["notes"]))
    said = cli(repo, "slice", "new", str(brief(repo, "noted", "`src/New Comp/x.ts`")), "--force").stdout
    check("slice new notes a backticked path with a space that names nothing",
          "note: the backticked path `src/New Comp/x.ts` names nothing in the repository yet" in said, said)


def parsed(work: Path, scope: str, heading: str = "## Done means",
           notes: list[str] | None = None) -> tuple[list[str], str]:
    """`Scope In` paths and problems of a brief whose scope line is `scope`, in a repository holding `work`'s files."""
    fields, problems = slices.parse_brief(f"# x\n\n## Task\nt\n\n## Branch\nclaude/x\n\n## Scope\nIn: {scope}\n\n"
                                          f"{heading}\n1. src/a.py prints x when run with python3\n", "claude/", work, notes)
    return fields["scope_in"], "; ".join(problems)


def test_scope_paths(work: Path) -> None:
    for path in ("src/Old Name/a.ts", "Read Me.md", "src/a.py", "tests/t.py", "src/Old/o.ts", "lib/l.ts",
                 "test/t.json", "docs/d.md", "app/x.ts"):
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("x", encoding="utf-8")
    read = {
        "`src/My Component/x.ts`": ["src/My Component/x.ts"],
        "`./src/My Component/x.ts`, `app/(new file)`": ["src/My Component/x.ts", "app/(new file)"],
        "src/Old Name/a.ts, Read Me.md": ["src/Old Name/a.ts", "Read Me.md"],
        "app/(auth)/login/page.tsx": ["app/(auth)/login/page.tsx"],
        "app/(auth), (shop)/cart/page.tsx": ["app/(auth)", "(shop)/cart/page.tsx"],
        "app/feed/(..)(..)photo/page.tsx, app/@modal/(.)photo/x.tsx": ["app/feed/(..)(..)photo/page.tsx",
                                                                       "app/@modal/(.)photo/x.tsx"],
        "app/[id]/page.tsx, app/[...slug]/(group)/@modal/x.tsx": ["app/[id]/page.tsx", "app/[...slug]/(group)/@modal/x.tsx"],
        "src/a.py (new file)": ["src/a.py"],
        "src/a.py (New), `tests/t.py` (new files), src/b (NEW Directory), src/c (new folder).": ["src/a.py", "tests/t.py",
                                                                                              "src/b", "src/c"],
        "src/a.py (tests/t.py)": ["src/a.py", "tests/t.py"],
        "src/a.py tests/t.py": ["src/a.py", "tests/t.py"],
        "src/*.py tests/t.py": ["src/*.py", "tests/t.py"],
    }
    for scope, paths in read.items():
        got, problems = parsed(work, scope)
        check(f"scope `{scope}` is read", got == paths and not problems, (got, problems))
    for scope in ("src/My Component/x.ts", "src/components/Foo Bar.tsx", "docs/Release Notes.md", "src/Old Name/x.ts",
                  "src/My lib/new.ts", "src/My setup.py", "docs/notes.v2 final.md", "test Data/x.json",
                  "src/new.py tests/new_test.py", "src/a.py src/new.py", "app/[a,b]/x", "src/[my dir]/x"):
        got, problems = parsed(work, scope)
        check(f"scope `{scope}` is refused with the backtick hint",
              f"nor a list of paths that do: {scope};" in problems and "between backticks" in problems, (got, problems))
    for scope in ("`a.py, b.py`", "`a.py b.py`", "`not the tests`", "`new dir/x.ts`", "`src/a.py, src/New Comp/x.ts`"):
        got, problems = parsed(work, scope)
        check(f"scope {scope} is refused, one path per pair of backticks",
              f"not one path: {scope.strip('`')};" in problems and "one path per pair of backticks" in problems,
              (got, problems))
    for scope, noted in (("`src/New Comp/x.ts`", ["src/New Comp/x.ts"]), ("`src/[my dir]/x`", ["src/[my dir]/x"]),
                         ("`Read Me.md`, `src/Old Name/*`, `src/new.ts`", [])):
        notes: list[str] = []
        got, problems = parsed(work, scope, notes=notes)
        check(f"scope {scope} is read, noting {noted}", got and not problems and notes == noted, (got, problems, notes))
    got, problems = parsed(work, "src/a.py " + "word " * 70)
    check("a long remark is refused, not a traceback", "not paths: word" in problems, problems)
    for remark in ("(only the parser)", "(new, small)", "(renewed)", "(new) src/b.py"):
        got, problems = parsed(work, f"src/a.py {remark}")
        check(f"remark `{remark}` is refused, pointing elsewhere",
              "not paths" in problems and "remarks elsewhere in the brief" in problems, (got, problems))
    got, problems = parsed(work, "src/a.py and more")
    check("prose is still refused, naming backticks", "not paths: and, more" in problems and "backticks" in problems, problems)
    got, problems = parsed(work, "src/a.py", "## Done Means:")
    check("`## Done Means:` with a colon is found", got == ["src/a.py"] and not problems, problems)

    for path, glob, inside in (("app/[id]/page.tsx", "app/[id]/page.tsx", True), ("app/[id]/page.tsx", "app/[id]", True),
                               ("app/[id]/page.tsx", "app/[id]/*.tsx", True), ("app/[...slug]/a.ts", "app/[...slug]/*", True),
                               ("app/(auth)/x.ts", "app/(auth)/*.ts", True), ("app/other/page.tsx", "app/[id]/*.tsx", False),
                               ("src/a1.py", "src/a[12].py", True)):
        check(f"in_scope: {path} {'is' if inside else 'is not'} in {glob}", slices.in_scope(path, [glob]) == inside)


def test_ci_word() -> None:
    cases = [([], "no-ci"), (["SUCCESS"], "ci-green"), (["SUCCESS", "SKIPPED", "NEUTRAL"], "ci-green"),
             (["SKIPPED", "NEUTRAL"], "ci-skipped"), (["SKIPPED"], "ci-skipped")]
    cases += [(["SUCCESS", state], "ci-failing") for state in ("FAILURE", "ACTION_REQUIRED", "STARTUP_FAILURE")]
    cases += [(["SUCCESS", state], "ci-running") for state in ("PENDING", "WAITING", "STALE", "REQUESTED", "")]
    for states, word in cases:
        got = slice_cli.ci_word({"statusCheckRollup": [{"conclusion": state.lower()} for state in states]})
        check(f"ci_word of {states} is {word}", got == word, got)
    got = slice_cli.ci_word({"statusCheckRollup": [{"status": "waiting", "conclusion": None}]})
    check("a waiting check run is running", got == "ci-running", got)


def body(work: Path) -> None:
    test_scope_paths(work / "paths")
    test_ci_word()
    test_verify_notes_function_growth(work / "growth")
    test_redispatch_keeps_reviews(work / "redispatch")
    test_review_cap(work / "cap")
    test_verify_waits_on_gate(work / "gate")
    test_verify_bad_table(work / "table")
    test_verify_non_ascii_scope(work / "uni")
    test_handback_approved_gate(work / "handback")
    test_handback_unwired_main(work / "unwired")


def main() -> int:
    return run("slice-cli-2-", body, lambda: (trust.passed, trust.failed))


if __name__ == "__main__":
    sys.exit(main())
