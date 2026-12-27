"""`nonslop slice ...` and `nonslop status`: the coordinator's deterministic half.

  nonslop slice new <brief.md> [--force]   lint a builder prompt, refuse scope overlap with a slice
                                           in flight, write the slice record
  nonslop slice verify <branch>            check the slice at its pushed head in a fresh worktree:
                                           slop checks, the project's gates, scope, docs the
                                           changed code is indexed to, default branch merged in. The builder's own claims are not consulted, and
                                           the config is the default branch's, not the branch's own.
  nonslop slice review <branch> <clean|minor|must-fix> --sha <sha>
                                           record a reviewer verdict against the head it judged
  nonslop slice close <branch> <merged|closed>
                                           also removes the branch's worktree and local branch
                                           when nothing in it is unsaved
  nonslop slice show <branch>
  nonslop status [--no-remote]             every slice branch and worktree: PR, head, record,
                                           what is stale, what holds unsaved work
  nonslop clean [--apply]                  list (remove, with --apply) the worktrees of merged or
                                           closed pull requests that hold no unsaved work, and the
                                           scratch of agents that have finished
  nonslop scratch rm <path>...             delete files or trees under the scratch directory;
                                           refuses symlinks, the root and nonslop's own state

No model is involved in any of these.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import docs_check
import gate
import slices
from gates import config_error, run_gates
from nonslop_config import (ConfigError, apply_profile, default_branch, git_out, load_config, main_root,
                            missing_base, no_attribution, pull_from_rest, read_json, state_dir, usage_error)

VERDICTS = ("clean", "minor", "must-fix")


def project() -> tuple[dict, Path]:
    loaded = load_config(Path.cwd())
    if loaded is None:
        sys.exit("nonslop: no .nonslop.toml here (run `nonslop init`)")
    return loaded


def prefix_of(config: dict) -> str:
    return config.get("done", {}).get("branch_prefix", "claude/")


def remote_head(root: Path, branch: str, fetch: bool = True, local: bool = True) -> str | None:
    if fetch:  # separately: a branch missing on origin must not stop the default branch from updating
        git_out(["fetch", "--quiet", "origin", default_branch(root)], root, timeout=120)
        git_out(["fetch", "--quiet", "origin", branch], root, timeout=120)
    for ref in (f"origin/{branch}", branch) if local else (f"origin/{branch}",):
        code, sha = git_out(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], root)
        if code == 0:
            return sha
    return None


def fetch_base(root: Path, base: str) -> bool:
    """Bring `origin/<base>` up to date. False when origin has no such branch (or cannot be read), so a
    tracking ref left from before it was deleted is not compared with. A name that is not one branch name
    (`*` would fetch every branch) is False too."""
    return git_out(["check-ref-format", f"refs/heads/{base}"], root)[0] == 0 and git_out(["fetch", "--quiet", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"],
                   root, timeout=120)[0] == 0


# ---------------------------------------------------------------- new

DEFAULT_MAX_IN_FLIGHT = 1


def max_in_flight(config: dict) -> int:
    section = config.get("slice", {})
    value = section.get("max_in_flight", DEFAULT_MAX_IN_FLIGHT) if isinstance(section, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    print(f"nonslop: [slice] max_in_flight must be an integer of 1 or more, got {value!r}; using {DEFAULT_MAX_IN_FLIGHT}")
    return DEFAULT_MAX_IN_FLIGHT

def review_cap(config: dict) -> int:
    section = config.get("slice", {})
    value = section.get("max_review_rounds", slices.DEFAULT_REVIEW_CAP) if isinstance(section, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    print(f"nonslop: [slice] max_review_rounds must be an integer of 1 or more, got {value!r}; using {slices.DEFAULT_REVIEW_CAP}")
    return slices.DEFAULT_REVIEW_CAP


def decide_text(ref: str) -> str:
    return (f"ACTION: decide {ref}: merge now (owner merges on GitHub) + follow-up slice for the open findings, "
            "or one more round")


def dispatched(existing: dict, fields: dict, brief: str) -> dict:
    """The record of a slice dispatched with the brief's `fields`, over what its branch held before."""
    record = {**fields, "status": "open", "brief": brief, "created": int(time.time()),
              "reviews": [], "dispatches": existing.get("dispatches", 0) + 1 if existing else 1}
    if existing.get("status") not in slices.OPEN:
        return record
    # A re-dispatch or rescope of the same slice: its review history must survive, or the
    # must-fix cap that escalates a slice that is not converging never fires.
    record = {**existing, **fields, "brief": brief, "dispatches": record["dispatches"],
              "status": "open" if existing["status"] == "blocked" else existing["status"]}
    if slices.rescoped(existing, fields):  # a verify judged the old scope and gate files
        record.pop("verify", None)
    return record


def cmd_new(args: list[str]) -> int:
    force = "--force" in args
    paths = [a for a in args if not a.startswith("--")]
    if len(paths) != 1 or any(a.startswith("--") and a != "--force" for a in args):
        usage_error("usage: nonslop slice new <brief.md> [--force]")
    config, root = project()
    try:
        text = Path(paths[0]).read_text(encoding="utf-8")
    except OSError as error:
        sys.exit(f"nonslop: {error}")
    notes: list[str] = []
    fields, problems = slices.parse_brief(text, prefix_of(config), root, notes)
    for path in notes:
        print(f"note: the backticked path `{path}` names nothing in the repository yet")
    missing = [glob for glob in fields["scope_in"] if not any(ch in glob for ch in "*?[") and not (root / glob).exists()]
    if missing:
        print(f"note: scope names paths that do not exist yet (fine if the slice creates them): {', '.join(missing)}")
    base, main = fields["base"], main_root(root) or root
    if base and base != default_branch(main) and not fetch_base(main, base):
        problems.append(f"base branch `{base}` (`## Branch`: from origin/{base}) is not on origin, or origin "
                        "cannot be read")
    if problems:
        print("nonslop: this brief is not ready to dispatch:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    existing = slices.load(config, root, fields["branch"])
    if existing and existing.get("status") in slices.OPEN and not force:
        print(f"nonslop: a slice record for `{fields['branch']}` is already open (status {existing['status']}). "
              "Use another branch name, close it with `nonslop slice close`, or pass --force to re-dispatch it "
              "with this brief (its reviews and must-fix count are kept).")
        return 1
    others = [r["branch"] for r in slices.all_records(config, root)
              if r.get("status") == "open" and r["branch"] != fields["branch"]]
    limit = max_in_flight(config)
    if len(others) >= limit:
        print(f"nonslop: {len(others)} slice(s) already open, the limit is {limit}: {', '.join(others)}")
        print("Finish or close one (`nonslop slice close`), or raise `[slice] max_in_flight` in .nonslop.toml. "
              "--force does not pass this limit.")
        return 1
    tracked = git_out(["-c", "core.quotePath=false", "ls-files"], root)[1].splitlines()
    clashes = slices.overlapping(fields, slices.all_records(config, root), tracked)
    if clashes and not force:
        print("nonslop: this slice's scope overlaps a slice in flight; two builders must not share a file:")
        for branch, shared in clashes.items():
            print(f"  - {branch}: {', '.join(shared[:6])}" + (f" (+{len(shared) - 6} more)" if len(shared) > 6 else ""))
        print("Narrow the scope, wait for that slice to merge, or pass --force if the overlap is intended.")
        return 1
    size = slices.scope_size(fields["scope_in"], tracked)
    if size > slices.MAX_SCOPE_FILES:
        print(f"{'note' if force else 'nonslop'}: Scope In covers {size} files, the limit is {slices.MAX_SCOPE_FILES}. "
              f"Slices over {slices.MAX_SCOPE_FILES} files cost about three times the tokens and draw about three times the must-fix findings.")
        if not force:
            print(f"Split it into vertical slices of {slices.MAX_SCOPE_FILES} files or fewer, or pass --force if one behaviour truly needs this many.")
            return 1
    brief, previous = str(Path(paths[0]).resolve()), {}

    def change(current: dict) -> dict:
        previous.update(current)
        return dispatched(current, fields, brief)

    record = slices.update(config, root, fields["branch"], change)
    if previous.get("status") in slices.OPEN:
        cleared = slices.rescoped(previous, fields)
        print(f"note: kept {len(previous.get('reviews') or [])} review(s) ({slices.must_fix_rounds(previous)} must-fix "
              f"round(s)){'' if cleared else ' and the verify result'} of the open record; replaced its title, "
              f"scope, done items and gate files{', so its verify result is cleared' if cleared else ''}")
    print(f"ok  {record['branch']}: {len(record['done'])} done item(s), scope {', '.join(record['scope_in'])}")
    return 0


# ---------------------------------------------------------------- verify

GATE_INTERVAL_S = 60
GATE_TIMEOUT_S = 600
VERIFY_STALE_S = 2 * 3600  # older than any verify runs: the machine wait, slop and the gates' shared deadline
GATE_LOG_MAX_AGE_S = 7 * 24 * 3600  # verify's per-run gate logs are kept this long


def machine_busy(path: Path) -> tuple[int, str]:
    """Wait as `nonslop gate --wait` does, so a verify beside a build or another verify does not exhaust
    the machine: up to GATE_TIMEOUT_S, and not at all on a park. The gate's last code, and its failing
    lines when it is not 0."""
    out, said = io.StringIO(), []
    real = sys.stdout

    def say(_line: str) -> None:
        if not said:
            failing = "; ".join(line.strip() for line in out.getvalue().splitlines() if "FAIL" in line)
            print(f"waiting for the machine gate before running the gates: {failing}", file=real, flush=True)
            said.append(True)

    with contextlib.redirect_stdout(out):
        code = gate.wait_until_clear(path, GATE_INTERVAL_S, GATE_TIMEOUT_S, say)
    if code == 0:
        return 0, ""
    lines = out.getvalue().splitlines()
    last = max((i for i, line in enumerate(lines) if line.startswith("memory ")), default=0)
    return code, "; ".join(line.strip() for line in lines[last:] if "FAIL" in line or line.startswith("PARK"))


def missing_slop_tools(tree: Path, changed: list[str], ref: str | None) -> list[str]:
    """The tools the slop checks had a use for on the changed files and could not find: they skip those without
    a word."""
    if str(slices.SLOP.parent) not in sys.path:
        sys.path.append(str(slices.SLOP.parent))
    import slop
    cfg = slop.load_config(tree, ref)
    need: set[str] = set()
    for path in changed:
        if (tree / path).is_file() and not slop.excluded(path, cfg):
            need.add("gitleaks")
            if lang := slop.lang_of(path, tree):
                need.update(["jscpd", *slop.TOOLS_BY_LANG.get(lang, [])])
    # these two run only where the project is set up for them
    if not (tree / "tsconfig.json").exists() or (tree / "node_modules" / ".bin" / "tsc").exists():
        need.discard("tsc")
    if not any((folder / "compile_commands.json").exists() for folder in (tree, tree / "build")):
        need.discard("clang-tidy")
    return sorted(tool for tool in need if not any(slop.have(name) for name in tool.split("|")))


def judge(config: dict, main: Path, record: dict, head: str, against: str, rules: str,
          trusted: dict | None) -> tuple[list[str], list[str], list[str]]:
    """Every check of the slice `record` at `head`, in a fresh worktree: what failed, notes, and what a pass does
    not prove. `against` is the ref the slice must contain. The slice is judged by `trusted`, the config at the
    ref `rules`; None when that ref has no config."""
    failures: list[str] = []
    notes: list[str] = []
    caveats: list[str] = []
    slop_args = ["--config-ref", rules] if has_config(main, rules) else []
    base = git_out(["merge-base", against, head], main)[1]
    if git_out(["merge-base", "--is-ancestor", against, head], main)[0] != 0:
        failures.append(f"`{record['branch']}` does not contain the current `{against}`: merge it in and re-run the checks")
    # The pid keeps two verifies of one head out of each other's tree.
    tree = state_dir(config, main) / "verify" / f"{head[:12]}-{os.getpid()}"
    # Each verify leaves its gate logs behind; only those per-run logs are pruned, never a gate-<name>.log.
    for log in tree.parent.iterdir() if tree.parent.is_dir() else ():
        if not re.fullmatch(r"gate-.+-[0-9a-f]{12}-\d+\.log", log.name):
            continue
        try:
            if time.time() - log.stat().st_mtime > GATE_LOG_MAX_AGE_S:
                log.unlink()
        except OSError:  # another verify pruned it first
            continue
    for left in tree.parent.glob("*"):  # leftovers of interrupted verifies, of any head
        named = re.fullmatch(r"[0-9a-f]{12}(?:-(\d+))?", left.name)
        if not named:
            continue
        pid = named[1] or ""
        # A pid that is ours, or one still running past any verify's length, was reused after a killed verify.
        live = pid.isdigit() and int(pid) != os.getpid() and pid_running(int(pid))
        try:
            fresh = time.time() - left.stat().st_mtime < VERIFY_STALE_S
        except OSError:  # its own verify removed it meanwhile
            continue
        if not (live and fresh):
            git_out(["worktree", "remove", "--force", str(left)], main)
    code, _ = git_out(["worktree", "add", "--detach", str(tree), head], main, timeout=120)
    if code != 0:
        sys.exit(f"nonslop: could not create a worktree for {head[:9]} at {tree}")
    try:
        tree_config = trusted
        if tree_config is None:  # the head's config is read only when the default branch has none
            loaded = load_config(tree)
            tree_config = loaded[0] if loaded else config
        try:
            if no_attribution(tree_config):
                failures.extend(slices.attribution_failures(main, against, head))
        except ConfigError as error:
            failures.append(f".nonslop.toml: {error}")
        try:
            check_commits, subject_max, need_body = slices.commit_settings(tree_config)
            if check_commits:
                failures.extend(slices.commit_failures(main, against, head, subject_max, need_body))
        except ConfigError as error:
            failures.append(f".nonslop.toml: {error}")
        if base:
            # core.quotePath=false: git would list src/é.py as "src/\303\251.py", outside any scope
            changed = git_out(["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{base}..{head}"],
                              main)[1].splitlines()
            if stray := slices.outside_scope(record, changed):
                failures.append(f"changed outside the slice's scope: {', '.join(stray[:8])}")
            failures.extend(slices.scratch_failures(main, base, head, slices.scratch_relative(tree_config)))
            try:
                check_docs, index = docs_check.settings(tree_config)
            except ConfigError as error:
                failures.append(f".nonslop.toml: {error}")
            else:
                if check_docs:
                    failures.extend(docs_check.docs_failures(main, base, head, index, rules))
            failures.extend(slices.slop_failures(tree, base, slop_args, record, notes))
            # before setup, which may install what the checks above did not have
            if missing := missing_slop_tools(tree, changed, rules if slop_args else None):
                caveats.append(f"slop tools missing: {', '.join(missing)}")
        log_dir = state_dir(config, main) / "verify"
        error = config_error(tree_config)
        gates = [] if error else tree_config.get("verify", {}).get("run") or tree_config.get("done", {}).get("run", [])
        setup = [] if error else tree_config.get("verify", {}).get("setup", [])
        if error:
            failures.append(f".nonslop.toml: {error}")
        elif gates or setup:
            code, busy = machine_busy(tree)
            if code == 2:  # parked on a low battery: a run could take the machine down with it
                failures.append(f"machine gate: {busy}")
            else:
                if code:  # a box that never clears (a small cloud VM) must not block every verify for good
                    print(f"gate still closed after {GATE_TIMEOUT_S / 60:g} min ({busy}); running anyway", flush=True)
                failures.extend(run_gates(tree_config, tree, log_dir, gates, tree.name, setup))
        if not (error or gates):
            caveats.insert(0, "slop checks and scope only: no gates configured")
            notes.append("no gates configured in [done].run or [verify].run: only slop checks and scope were verified")
    finally:
        git_out(["worktree", "remove", "--force", str(tree)], main)
    return failures, notes, caveats


def has_config(root: Path, ref: str) -> bool:
    return git_out(["cat-file", "-e", f"{ref}:.nonslop.toml"], root)[0] == 0


def committed_config(root: Path, ref: str) -> dict | None:
    """The config committed at `ref`, as it stands in the file; None when there is none."""
    code, text = git_out(["show", f"{ref}:.nonslop.toml"], root)
    if code != 0:
        return None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{ref}:.nonslop.toml: {error}") from None


def cmd_verify(args: list[str]) -> int:
    if len(args) != 1:
        usage_error("usage: nonslop slice verify <branch>")
    config, root = project()
    branch = args[0]
    main = main_root(root) or root
    default = default_branch(main)
    head = remote_head(main, branch, local=False)
    if head is None:
        if remote_head(main, branch, fetch=False):
            sys.exit(f"nonslop: `{branch}` is not on origin: push it, then verify (verify checks the pushed head)")
        sys.exit(f"nonslop: no branch `{branch}` on origin or locally")
    # Without it the config judged by would be the branch's own, and scope and slop checks would have no base.
    if problem := missing_base(main, default, head):
        sys.exit(f"nonslop: {problem}")
    record = slices.load(config, main, branch)
    if not record.get("scope_in"):
        sys.exit("nonslop: no slice record: run `nonslop slice new <brief>` first")
    against = slices.base_of(record, main)
    if against != default and not fetch_base(main, against):
        sys.exit(f"nonslop: this slice's base `{against}` is not on origin (deleted since `slice new`?), or origin "
                 "cannot be read. Name the pull request's base in the brief's `## Branch` line, re-run "
                 "`nonslop slice new <brief> --force`, then verify")
    unwired: list[str] = []
    # The default branch's config judges the branch: the branch's own could switch off what checks it.
    try:
        default_config = committed_config(main, f"origin/{default}")
    except ConfigError as error:
        sys.exit(f"nonslop: {error}")
    if default_config is not None:
        default_config = apply_profile(default_config)
    else:
        unwired.append(f"origin/{default} has no .nonslop.toml: verified with the branch's own config")
    failures, notes, caveats = judge(config, main, record, head, f"origin/{against}", f"origin/{default}", default_config)
    notes = unwired + notes
    verdict = {"sha": head, "base": against, "ok": not failures, "failures": failures, "notes": notes,
               "ts": int(time.time())}
    record_verify(config, main, record, verdict)
    ok = not failures
    for line in notes:
        print(f"note: {line}")
    for failure in failures:
        print(f"FAIL {failure}")
    if ok:
        print(f"ok  {branch} verified at {head[:9]}" + "".join(f" ({caveat})" for caveat in caveats))
    else:
        print(f"FAIL {branch} at {head[:9]}: {len(failures)} failure(s)")
    print(json.dumps({"type": "verdict", "slice": branch, "sha": head, "ok": ok, "failures": len(failures)}))
    return 0 if ok else 1


def record_verify(config: dict, main: Path, judged: dict, verdict: dict) -> None:
    """Put `verdict` in the record, unless the slice was rescoped since `judged`, the record it was reached by:
    then it says nothing about the slice, and `verdict["failures"]` says so."""
    def change(current: dict) -> dict | None:
        if not current:
            verdict["failures"].append("the slice record is missing: nothing was recorded")
            return None
        if slices.rescoped(judged, current):
            verdict["failures"].append("the slice was rescoped while verify ran: verify again")
            return current
        current["verify"] = verdict
        if verdict["ok"] and current.get("status") == "released":
            current["status"] = "open"  # what was let go unresolved has since been proven
        return current

    slices.update(config, main, judged["branch"], change)


# ---------------------------------------------------------------- review / close / show

def record_review(config: dict, main: Path, branch: str, head: str, verdict: str) -> dict:
    def change(record: dict) -> dict:
        record = record or {"branch": branch, "status": "open", "scope_in": [], "done": []}
        reviews = [r for r in record.get("reviews", []) if r.get("sha") != head]
        record["reviews"] = [*reviews, {"sha": head, "verdict": verdict, "ts": int(time.time())}]
        return record

    return slices.update(config, main, branch, change)


def cmd_review(args: list[str]) -> int:
    sha = None
    if "--sha" in args:
        at = args.index("--sha")
        sha = args[at + 1] if at + 1 < len(args) else ""
        args = args[:at] + args[at + 2:]
    # The verdict is for the commit the reviewer judged; a short prefix could name another one.
    if len(args) != 2 or args[1] not in VERDICTS or not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha or ""):
        usage_error("usage: nonslop slice review <branch> <clean|minor|must-fix> --sha <sha of 7+ hex characters>")
    config, root = project()
    branch, verdict = args
    main = main_root(root) or root
    head = remote_head(main, branch)
    if head is None:
        sys.exit(f"nonslop: no branch `{branch}` on origin or locally")
    if not head.startswith(sha.lower()):
        print(f"nonslop: the reviewer judged {sha[:9]} but `{branch}` is now at {head[:9]}. "
              "That verdict is stale: review the new head.")
        return 1
    record = record_review(config, main, branch, head, verdict)
    rounds = slices.must_fix_rounds(record)
    print(f"ok  {branch} at {head[:9]}: {verdict} (must-fix rounds so far: {rounds})")
    if verdict == "must-fix" and rounds >= review_cap(config):
        print(f"ESCALATE: {rounds} must-fix rounds have not converged. Stop sending it back and bring the owner one decision. "
              + decide_text(branch))
    return 0


def cmd_close(args: list[str]) -> int:
    if len(args) != 2 or args[1] not in ("merged", "closed"):
        usage_error("usage: nonslop slice close <branch> <merged|closed>")
    config, root = project()
    branch = args[0]
    if not slices.load(config, root, branch):
        sys.exit(f"nonslop: no slice record for `{branch}`")
    slices.touch(config, root, branch, status=args[1])
    print(f"ok  {branch}: {args[1]}")
    main = main_root(root) or root
    entry = next((e for e in worktree_entries(main)[1:] if e["branch"] == branch), None)
    if entry is None:
        return 0
    pr = (pull_requests(main, limit=CLEAN_PR_LIMIT)[0] or {}).get(branch)
    reason = keep_reason(entry, pr) if managed(main, entry, prefix_of(config)) else NOT_MANAGED
    removed, note = (False, reason) if reason else remove_worktree(main, entry, pr)
    if removed:
        print(f"removed worktree {entry['path']}" + (f"; {note}" if note else f" and local branch {branch}"))
    else:
        print(f"kept worktree {entry['path']}: {note}")
    return 0


def cmd_show(args: list[str]) -> int:
    if len(args) != 1:
        usage_error("usage: nonslop slice show <branch>")
    config, root = project()
    record = slices.load(config, root, args[0])
    if not record:
        sys.exit(f"nonslop: no slice record for `{args[0]}`")
    print(json.dumps(record, indent=2))
    return 0


def cmd_slice(args: list[str]) -> int:
    commands = {"new": cmd_new, "verify": cmd_verify, "review": cmd_review, "close": cmd_close, "show": cmd_show}
    if not args or args[0] not in commands:
        print((__doc__ or "").strip())
        return 2
    return commands[args[0]](args[1:])


# ---------------------------------------------------------------- status

def worktree_entries(root: Path) -> list[dict]:
    """Every worktree, the main checkout first: path, branch (None when detached), lock reason (None
    when not locked)."""
    out: list[dict] = []
    for line in git_out(["worktree", "list", "--porcelain"], root)[1].splitlines():
        if line.startswith("worktree "):
            out.append({"path": Path(line[9:]), "branch": None, "locked": None})
        elif out and line.startswith("branch refs/heads/"):
            out[-1]["branch"] = line[18:]
        elif out and (line == "locked" or line.startswith("locked ")):
            out[-1]["locked"] = line[7:]
    return out


def worktrees(root: Path) -> dict[str, Path]:
    """branch -> worktree path, for every worktree that is on a branch."""
    return {entry["branch"]: entry["path"] for entry in worktree_entries(root) if entry["branch"]}


PULLS = "repos/{owner}/{repo}"  # gh fills in the repository of the working directory


def gh_json(root: Path, path: str) -> tuple[object, str]:
    """One REST answer and "", or None and gh's error. REST, not `gh pr`: cloud sessions refuse GraphQL."""
    try:
        result = subprocess.run(["gh", "api", path], cwd=root, capture_output=True, text=True, timeout=40, check=False)
    except FileNotFoundError:
        return None, "gh is not installed"
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"gh api {path}: {error}"
    if result.returncode != 0:
        return None, (result.stderr.strip().splitlines() or [f"gh api {path} exited {result.returncode}"])[-1]
    try:
        return json.loads(result.stdout), ""
    except json.JSONDecodeError:
        return None, f"gh api {path} did not answer JSON"


def pull_requests(root: Path, limit: int = 100) -> tuple[dict[str, dict] | None, str]:
    """The newest `limit` pull requests by head branch, the newest kept per branch: number, headRefName,
    headRefOid, state and isDraft. (None, gh's error) when GitHub is unreadable."""
    out: dict[str, dict] = {}
    for page in range(1, -(-limit // 100) + 1):
        rows, error = gh_json(root, f"{PULLS}/pulls?state=all&per_page=100&page={page}")
        if error or not isinstance(rows, list):
            return None, error or "the pull request list is not a list"
        for row in rows:  # newest first
            pull = pull_from_rest(row)
            if pull is not None:
                out.setdefault(pull["headRefName"], {**pull, "isDraft": bool(row.get("draft"))})
        if len(rows) < 100:
            break
    return out, ""


def open_pr_details(root: Path, pr: dict) -> str:
    """Add mergeable and statusCheckRollup, as GitHub's GraphQL names them, to an open pull request; gh's
    error when GitHub is unreadable, else ""."""
    detail, error = gh_json(root, f"{PULLS}/pulls/{pr['number']}")
    runs, error = (None, error) if error else gh_json(root, f"{PULLS}/commits/{pr['headRefOid']}/check-runs?per_page=100")
    combined, error = (None, error) if error else gh_json(root, f"{PULLS}/commits/{pr['headRefOid']}/status")
    if error:
        return error
    mergeable = detail.get("mergeable") if isinstance(detail, dict) else None
    pr["mergeable"] = "CONFLICTING" if mergeable is False else "MERGEABLE" if mergeable else "UNKNOWN"
    rollup = [{"status": r.get("status"), "conclusion": r.get("conclusion")}
              for r in (runs.get("check_runs") if isinstance(runs, dict) else None) or [] if isinstance(r, dict)]
    rollup += [{"state": s.get("state")}
               for s in (combined.get("statuses") if isinstance(combined, dict) else None) or [] if isinstance(s, dict)]
    pr["statusCheckRollup"] = rollup
    return ""


def ci_word(pr: dict) -> str:
    states = [(c.get("conclusion") or c.get("state") or c.get("status") or "").upper() for c in pr.get("statusCheckRollup") or []]
    if not states:
        return "no-ci"
    if any(s in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE") for s in states):
        return "ci-failing"
    if any(s not in ("SUCCESS", "SKIPPED", "NEUTRAL") for s in states):  # pending, waiting, stale or unknown
        return "ci-running"
    return "ci-green" if "SUCCESS" in states else "ci-skipped"


def slice_lines(config: dict, root: Path, remote: bool) -> tuple[list[str], str, bool]:
    """The status lines, gh's error when GitHub was to be read and could not be, and whether origin was
    fetched."""
    main = main_root(root) or root
    prefix = prefix_of(config)
    default = default_branch(main)
    cap = review_cap(config)
    fetched = remote and git_out(["fetch", "--quiet", "--prune", "origin"], main, timeout=120)[0] == 0
    records = {r["branch"]: r for r in slices.all_records(config, main)}
    trees = worktrees(main)
    prs, unreadable = pull_requests(main) if remote else (None, "")
    refs = git_out(["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"], main)[1].splitlines()
    branches = {ref.removeprefix("origin/") for ref in refs}
    names = sorted(b for b in branches | set(records) | set(trees) if b.startswith(prefix)
                   and (b in branches or b in trees or records.get(b, {}).get("status") in slices.OPEN))
    lines, detail_errors = [], []
    for branch in names:
        record = records.get(branch, {})
        against = record.get("base") or default
        if record.get("status") in ("merged", "closed") and branch not in trees and (prs or {}).get(branch, {}).get("state") != "OPEN":
            continue
        head = remote_head(main, branch, fetch=False) or ""
        parts = [f"{branch} @{head[:9] or 'no-commit'}"]
        actions = []
        if prs is not None:
            pr = prs.get(branch)
            if pr is None:
                parts.append("no PR")
                actions.append("open the pull request, ready, not draft (or the builder died before it): reconcile before re-dispatching")
            else:
                # One pull request GitHub will not describe leaves the others readable.
                error = open_pr_details(main, pr) if pr["state"] == "OPEN" and "statusCheckRollup" not in pr else ""
                if error:
                    detail_errors.append(f"PR #{pr['number']}: {error}")
                ci = "ci-unknown" if error else ci_word(pr)
                parts.append(f"PR #{pr['number']} {pr['state'].lower()}{' draft' if pr.get('isDraft') else ''} {ci}")
                if pr["state"] == "MERGED" and record.get("status") != "merged":
                    actions.append(f"merged: `nonslop slice close {branch} merged` (removes its worktree when nothing in it is unsaved)")
                if pr["state"] == "OPEN" and pr.get("mergeable") == "CONFLICTING":
                    where = "the default branch" if against == default else f"`{against}`"
                    actions.append(f"conflicts with {where}: have the builder merge it in")
        if against != default and git_out(["rev-parse", "--verify", "-q", f"origin/{against}"], main)[0] != 0:
            parts.append(f"base {against} not on origin")
        elif head and git_out(["merge-base", "--is-ancestor", f"origin/{against}", head], main)[0] != 0:
            parts.append(f"behind {against}")
        if not record:
            parts.append("no slice record")
        else:
            parts.append(f"record {record.get('status', '?')}")
            if record.get("status") == "released":
                actions.append("released with finish checks failing: do not treat as DONE; `nonslop slice verify` or re-dispatch")
            if record.get("status") == "blocked":
                actions.append("builder is BLOCKED: answer it from the rules or state, or decide it yourself")
            verify, review = record.get("verify") or {}, slices.last_review(record)
            parts.append("verify " + ("none" if not verify else ("stale" if verify.get("sha") != head else
                                                                 "ok" if verify.get("ok") else "FAILED")))
            parts.append("review " + ("none" if not review else
                                      review["verdict"] if slices.review_holds(main, record, head) else "stale"))
            if slices.must_fix_rounds(record) >= cap:
                actions.append(f"{slices.must_fix_rounds(record)} must-fix rounds: " + decide_text(branch))
        if tree := trees.get(branch):
            unsaved = slices.unsaved(tree, (prs or {}).get(branch))
            parts.append(f"worktree {tree}" + "".join(f" {word}" for word in unsaved))
            untracked = slices.untracked_only(tree) if unsaved == ["DIRTY"] else []
            if untracked:
                shown = ", ".join(untracked[:3]) + (f" and {len(untracked) - 3} more" if len(untracked) > 3 else "")
                actions.append(f"worktree holds only untracked files: {shown}; build output belongs in `.gitignore`, "
                               "anything else is work that is nowhere else: commit and push it. Kept until then")
            elif unsaved:
                actions.append("worktree holds work that is nowhere else: do not remove it; resume or commit and push it")
        lines.append("- " + " | ".join(parts))
        lines.extend(f"    -> {action}" for action in actions)
    return lines, unreadable or "; ".join(detail_errors), fetched


def branch_exists(branch: str, root: Path) -> bool:
    """Whether the branch is a local branch or an origin tracking ref. Reads refs only, never the network."""
    return any(git_out(["show-ref", "--verify", "--quiet", ref], root)[0] == 0
               for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"))


def state_freshness(root: Path, relative: str, text: str) -> str:
    """One warning line when the local state file is not what the remote default branch has.

    Judged from the refs already there, so that the session start waits for no fetch; `status` fetches
    first. The local file is still the one printed: a coordinator's edits stay local until one state PR per
    session, so they may be the only copy of the last session's state. A main checkout that is behind
    (nothing pulls it) is told to update keeping those edits, never to prefer origin's copy.
    No such ref: say nothing.
    """
    default = default_branch(root)
    if git_out(["rev-parse", "--verify", "-q", f"origin/{default}"], root)[0] != 0:
        return ""
    code, remote_text = git_out(["show", f"origin/{default}:./{relative}"], root)
    if code == 0 and remote_text == text.strip():
        return ""
    main = main_root(root) or root
    code, behind = git_out(["rev-list", "--count", f"HEAD..origin/{default}"], main)
    if code != 0:
        return (f"WARNING: this {relative} differs from origin/{default}:{relative} and it is unknown whether "
                f"the main checkout is behind; keep any local edits, they may be the only copy.")
    if behind == "0":
        return (f"WARNING: this {relative} has uncommitted or unmerged edits; trust it over "
                f"origin/{default}:{relative}.")
    lag = f"the main checkout's HEAD is {behind} commit(s) behind origin/{default}"
    if git_out(["rev-list", "--count", f"origin/{default}..HEAD", "--", relative], root)[1] not in ("", "0"):
        return (f"WARNING: this {relative} has commits not on origin/{default} and {lag}: run "
                f"`git -C {main} merge origin/{default}` (keeps the commits; on a {relative} conflict keep both "
                f"sides' content), then trust the local file.")
    if git_out(["diff", "--quiet", "HEAD", "--", relative], root)[0] != 0:
        return (f"WARNING: this {relative} has uncommitted edits and {lag}: run "
                f"`git -C {main} checkout --merge --detach origin/{default}` (merges the edits in; on a conflict "
                f"resolve the markers keeping both sides), then trust the local file.")
    return f"WARNING: {lag}: run `git -C {main} checkout --detach origin/{default}`, then read {relative} again."


def plugin_version() -> str:
    manifest = Path(__file__).resolve().parent.parent / ".claude-plugin" / "plugin.json"
    return str(json.loads(manifest.read_text(encoding="utf-8"))["version"])


def hooks_version_file(config: dict, root: Path) -> Path:
    """Where the hooks write their version, in the main checkout's scratch. Nothing is created here."""
    return (main_root(root) or root) / slices.scratch_relative(config) / "nonslop" / "hooks-version"


def record_hooks_version(config: dict, root: Path) -> None:
    with contextlib.suppress(OSError, ValueError, KeyError):  # without a record the CLI says nothing
        path, version = hooks_version_file(config, root), plugin_version()
        if not path.is_file() or path.read_text(encoding="utf-8") != version:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(version, encoding="utf-8")


def version_key(version: str) -> tuple:
    return tuple(int(part) for part in version.split("."))


def warn_other_version(cwd: Path) -> None:
    """One line on stderr when this CLI is older than the hooks last recorded for the project around `cwd`. The
    record is one per project, so an older one only says that an older session started last. No record, or one
    that cannot be read, says nothing."""
    with contextlib.suppress(Exception):  # runs before every command: a mistyped config must not stop one here
        if loaded := load_config(cwd):
            hooks, here = hooks_version_file(*loaded).read_text(encoding="utf-8").strip(), plugin_version()
            if re.fullmatch(r"\d+(\.\d+)+", hooks) and version_key(here) < version_key(hooks):
                print(f"nonslop: warning: this `nonslop` is {here}, older than the project's hooks ({hooks}); run "
                      "/reload-plugins, then resume or restart the session if the warning stays", file=sys.stderr)


def cmd_status(args: list[str]) -> int:
    if any(arg != "--no-remote" for arg in args):
        usage_error("usage: nonslop status [--no-remote]")
    config, root = project()
    lines, unreadable, fetched = slice_lines(config, root, remote="--no-remote" not in args)
    relative = config.get("state", {}).get("file")
    if fetched and relative and (root / relative).is_file():  # offline: say nothing
        text = (root / relative).read_text(encoding="utf-8", errors="replace")
        if warning := state_freshness(root, relative, text):
            print(warning)
    if unreadable:
        print(f"GitHub unreadable: {unreadable}")
    print("\n".join(lines) if lines else "no slices in flight")
    released = read_json(state_dir(config, root) / "done-check.json")
    stuck = [key for key, value in released.items()
             if value.get("failures") and branch_exists(key.removesuffix(":offbranch"), root)]
    if stuck:
        print(f"finish checks currently failing for: {', '.join(sorted(stuck))}")
    return 0


# ---------------------------------------------------------------- clean

CLEAN_PR_LIMIT = 1000
NOT_MANAGED = "not a slice branch's worktree under .claude/worktrees/"
UNSAVED_WHY = {"DIRTY": "uncommitted changes", "UNREADABLE": "git could not read it",
               "UNPUSHED": "commits on no remote and in no merged or closed pull request"}


def pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def managed(main: Path, entry: dict, prefix: str) -> bool:
    """Only a slice branch's worktree under `.claude/worktrees/`, where agents get theirs, is ever
    removed: other worktrees are the owner's."""
    return bool(entry["branch"]) and entry["branch"].startswith(prefix) and \
        (main / ".claude" / "worktrees").resolve() in entry["path"].resolve().parents


def keep_reason(entry: dict, pr: dict | None) -> str:
    """Why this worktree must stay, or "" when removing it loses nothing. A lock whose reason names
    a pid that has exited (an agent that died) does not keep it. A directory already deleted keeps
    nothing; whether its branch may go is decided at removal."""
    path, locked = entry["path"], entry["locked"]
    if locked is not None:
        pid = re.search(r"\bpid (\d+)", locked)
        if pid is None:
            return f"locked: {locked or 'no reason given'}"
        if pid_running(int(pid[1])):
            return f"locked by running pid {pid[1]}"
    if not path.exists():
        return ""
    here = Path.cwd().resolve()
    if here == path.resolve() or path.resolve() in here.parents:
        return "it is the current directory"
    if pr is not None and pr["state"] in ("MERGED", "CLOSED") and not slices.pr_holds(path, "HEAD", pr):
        return "no PR for current commits"
    if unsaved := slices.unsaved(path, pr):
        return "unsaved work: " + "; ".join(UNSAVED_WHY[word] for word in unsaved)
    return ""


def remove_worktree(main: Path, entry: dict, pr: dict | None) -> tuple[bool, str]:
    """Unlock, `git worktree remove` without --force (or prune a directory deleted by hand), then
    delete the local branch unless it holds commits that are nowhere else. Returns (worktree removed,
    note). Call only after `keep_reason` returned ""."""
    path, branch = entry["path"], entry["branch"]
    if entry["locked"] is not None:
        git_out(["worktree", "unlock", str(path)], main)
    if path.exists():
        result = subprocess.run(["git", "worktree", "remove", str(path)], cwd=main, capture_output=True, text=True,
                                timeout=120, check=False)
        if result.returncode != 0:
            return False, "git refused to remove it: " + (result.stderr.strip() or "no message")
    else:
        git_out(["worktree", "prune"], main)
    if not branch:
        return True, ""
    if why := slices.unpushed(main, branch, pr):
        return True, f"kept local branch {branch}: {UNSAVED_WHY[why]}"
    git_out(["branch", "-D", branch], main)
    return True, ""


def disk_size(path: Path, deadline: float | None = None) -> int | None:
    """Bytes on disk under `path`, as du counts them; None when time.monotonic() passes `deadline` first."""
    total, stack = 0, [path]
    while stack:
        if deadline is not None and time.monotonic() > deadline:
            return None
        try:
            with os.scandir(stack.pop()) as entries:
                for item in entries:
                    try:
                        total += item.stat(follow_symlinks=False).st_blocks * 512
                        if item.is_dir(follow_symlinks=False):
                            stack.append(Path(item.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def human(size: int) -> str:
    for unit, scale in (("G", 1 << 30), ("M", 1 << 20), ("K", 1 << 10)):
        if size >= scale:
            return f"{size / scale:.1f}{unit}"
    return f"{size}B"


def clean_reason(entry: dict, pr: dict | None) -> str:
    """Why `clean` keeps this worktree: only a merged or closed pull request's worktree can go."""
    if pr is None:
        return "no pull request"
    if pr["state"] not in ("MERGED", "CLOSED"):
        return f"PR #{pr['number']} {pr['state'].lower()}"
    return keep_reason(entry, pr)


SCRATCH_SETTLE = 30 * 60  # seconds a finished marker must stand, unwritten after, before clean removes the scratch


def scratch_config(main: Path) -> dict:
    """The config whose `[env] scratch` says what `scratch rm` and `clean` may delete under: the default
    branch's, as verify reads it, so a worktree's own .nonslop.toml cannot point them at the project's
    files. Without one on the default branch, the main checkout's."""
    code, text = git_out(["show", f"origin/{default_branch(main)}:.nonslop.toml"], main)
    if code == 0:
        try:
            return apply_profile(tomllib.loads(text))
        except tomllib.TOMLDecodeError as error:
            sys.exit(f"nonslop: origin/{default_branch(main)}:.nonslop.toml: {error}")
    loaded = load_config(main)
    if loaded is None:
        sys.exit("nonslop: no .nonslop.toml on the default branch or in the main checkout")
    return loaded[0]


def written_since_finished(folder: Path) -> bool:
    """Whether the agent may still be running: its finished marker is younger than SCRATCH_SETTLE (a
    builder whose stop the finish checks refused works on after it), or anything in its scratch changed
    after the marker was written."""
    try:
        marked = (folder / slices.FINISHED).stat().st_mtime
    except OSError:
        return True
    if time.time() - marked < SCRATCH_SETTLE:
        return True
    for top, dirs, files in os.walk(folder):  # does not follow symlinks
        for name in (*dirs, *files):
            with contextlib.suppress(OSError):  # gone meanwhile: nothing written there
                if os.lstat(os.path.join(top, name)).st_mtime > marked:
                    return True
    return False


def clean_scratch(main: Path, apply: bool) -> None:
    """The scratch of agents that have finished: listed, or with `apply` removed through the checks of
    `scratch rm`. A running agent's scratch has no finished marker and is not looked at."""
    main = Path(os.path.realpath(main))  # remove_scratch opens every directory above it without following links
    config = scratch_config(main)
    if why := slices.scratch_setting_error(config, main):
        print(f"keep    every scratch: {why}")
        return
    relative = slices.scratch_relative(config)
    for folder in slices.finished_scratch(main / relative):
        if written_since_finished(folder):
            print(f"keep    scratch {folder}: its agent stopped less than {SCRATCH_SETTLE // 60} min ago or wrote "
                  "to it since, so it may be running again")
            continue
        # read from the checkout down: what lies above it is not the scratch's to judge
        path, why = slices.scratch_target(os.path.relpath(folder, main), main, [(main, relative)])
        if path is None:
            if why:
                print(f"keep    scratch {folder}: {why}")
            continue
        if not apply:
            print(f"remove  scratch {folder} (its agent has finished)")
            continue
        error = slices.remove_scratch(path)
        print(f"keep    scratch {folder}: {error}" if error else f"removed scratch {folder}")


def cmd_clean(args: list[str]) -> int:
    if any(arg != "--apply" for arg in args):
        usage_error("usage: nonslop clean [--apply]")
    apply = bool(args)
    config, root = project()
    main = main_root(root) or root
    clean_scratch(main, apply)
    prs, unreadable = pull_requests(main, limit=CLEAN_PR_LIMIT)
    if prs is None:
        print(f"nonslop: GitHub unreadable ({unreadable}), so no pull request is known to be merged "
              "or closed: no worktree removed")
        return 1
    removable = []
    for entry in worktree_entries(main)[1:]:  # the first is the main checkout
        path, branch = entry["path"], entry["branch"]
        pr = prs.get(branch) if branch else None
        reason = clean_reason(entry, pr) if managed(main, entry, prefix_of(config)) else NOT_MANAGED
        if reason:
            print(f"keep    {path} ({branch or 'detached'}): {reason}")
        else:
            removable.append((entry, pr))
    if not removable:
        print("nothing to remove")
        return 0
    freed = count = 0
    for entry, pr in removable:
        size = disk_size(entry["path"]) or 0
        what = f"{entry['path']} ({entry['branch']}, PR #{pr['number']} {pr['state'].lower()}, {human(size)})"
        if not apply:
            print(f"remove  {what}")
            freed += size
            continue
        # Checked again right before removing: an agent may have started in it since the listing.
        removed, note = (False, why) if (why := clean_reason(entry, pr)) else remove_worktree(main, entry, pr)
        if not removed:
            print(f"keep    {what}: {note}")
            continue
        print(f"removed {what}" + (f"; {note}" if note else ""))
        freed, count = freed + size, count + 1
        record = slices.load(config, main, entry["branch"])
        if record.get("status") in slices.OPEN:
            slices.touch(config, main, entry["branch"], status="merged" if pr["state"] == "MERGED" else "closed")
    if apply:
        print(f"removed {count} worktree(s), freed {human(freed)}")
    else:
        print(f"{len(removable)} worktree(s), {human(freed)}, can go: `nonslop clean --apply`")
    return 0


# ---------------------------------------------------------------- scratch

def cmd_scratch(args: list[str]) -> int:
    """`nonslop scratch rm <path>...`: delete files or trees under the scratch directory, never through a
    symlink. Every path is checked before anything is deleted: one refusal deletes nothing."""
    if len(args) < 2 or args[0] != "rm":
        usage_error("usage: nonslop scratch rm <path>...")
    root = project()[1]
    main = main_root(root) or root
    config = scratch_config(main)
    if why := slices.scratch_setting_error(config, main):
        print(f"nonslop: scratch rm: refused every path: {why}", file=sys.stderr)
        return 1
    relative = slices.scratch_relative(config)
    # the main checkout's scratch, and a linked worktree's own
    roots = list(dict.fromkeys((top, relative) for top in (main, root)))
    cwd = Path.cwd()
    targets, refused = [], False
    for raw in args[1:]:
        path, why = slices.scratch_target(raw, cwd, roots)
        if why:
            print(f"nonslop: scratch rm: refused `{raw}`: {why}", file=sys.stderr)
            refused = True
        elif path is None:
            print(f"nothing to remove at `{raw}`")
        else:
            targets.append((raw, path))
    if refused:
        print("nonslop: scratch rm: nothing deleted", file=sys.stderr)
        return 1
    failed = False
    for raw, path in targets:
        if error := slices.remove_scratch(path):
            print(f"nonslop: scratch rm: could not delete `{raw}`: {error}", file=sys.stderr)
            failed = True
        else:
            print(f"removed {path}")
    return 1 if failed else 0
