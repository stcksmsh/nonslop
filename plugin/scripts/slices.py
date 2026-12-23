"""Slice records: what one slice promised, and what has been proven about it since.

One JSON file per slice branch under the main checkout's scratch, `nonslop/slices/`. The
coordinator creates it from the builder prompt (`nonslop slice new`); the done-check, the
independent verify and the recorded reviews add to it; the merge guard reads it. Everything in a
record that says "passed" is pinned to the commit it was true for, so a later push makes it stale
instead of leaving it looking current.
"""

import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from nonslop_config import (ConfigError, attribution_lines, default_branch, git_out, read_json, state_dir,
                            write_json)

REQUIRED_SECTIONS = ("task", "branch", "scope", "done means")
OPEN = ("open", "blocked", "released")
DEFAULT_REVIEW_CAP = 2
SLOP = Path(__file__).resolve().parent.parent / "tools" / "slopstop" / "slop.py"


def record_path(config: dict, cwd: Path, branch: str) -> Path:
    return state_dir(config, cwd) / "slices" / (re.sub(r"[^A-Za-z0-9_.-]", "_", branch) + ".json")


def load(config: dict, cwd: Path, branch: str) -> dict:
    return read_json(record_path(config, cwd, branch))


def save(config: dict, cwd: Path, record: dict) -> None:
    record["updated"] = int(time.time())
    write_json(record_path(config, cwd, record["branch"]), record)


def touch(config: dict, cwd: Path, branch: str, **fields: object) -> dict:
    """Update a record, creating a bare one for a slice that was dispatched without a brief."""
    record = load(config, cwd, branch) or {"branch": branch, "status": "open", "scope_in": [], "done": [],
                                           "reviews": [], "created": int(time.time())}
    record.update(fields)
    save(config, cwd, record)
    return record


def base_of(record: dict, cwd: Path) -> str:
    """The branch a slice is compared with: the brief's `from origin/<base>`, else the default branch.
    It never says where the slice's rules are read from: that stays the default branch."""
    return record.get("base") or default_branch(cwd)


def record_files(config: dict, cwd: Path) -> list[tuple[Path, dict]]:
    """Every record file with what it holds, malformed ones included."""
    directory = state_dir(config, cwd) / "slices"
    return [(path, read_json(path)) for path in sorted(directory.glob("*.json"))] if directory.is_dir() else []


def all_records(config: dict, cwd: Path) -> list[dict]:
    return [record for _, record in record_files(config, cwd) if record.get("branch")]


def sections(text: str) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            current = heading[1].lower().rstrip(": ")
            out[current] = []
        elif current is not None:
            out[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in out.items()}


ROUTE_SEGMENT = re.compile(r"(?<=[/\x02])\(([^\s(),/]*)\)|(?<![^\s,])\(([^\s(),/]*)\)(?=[^\s,]*/)")
# A bracketed remark that closes an entry: before a comma or the end of the line.
REMARK = re.compile(r"\(([^()]*)\)(?:\s*[.;](?=\s*$))?(?=\s*(?:,|$))")


def _is_path(word: str, root: Path | None) -> bool:
    return bool(re.search(r"[/.*?\[\x00]", word)) or (root is not None and (root / word).exists())


def _protect(line: str, root: Path | None) -> tuple[str, list[str]]:
    """Set aside what must not be split: backticked text (returned apart, `\x00<n>\x00` in its place) and
    route segments such as `app/(auth)/x` (their brackets become `\x01` and `\x02`). Remarks are dropped."""
    quoted: list[str] = []

    def keep(match: re.Match) -> str:
        quoted.append(match[1].strip())
        return f" \x00{len(quoted) - 1}\x00 "

    line = re.sub(r"`([^`]+)`", keep, line).replace("`", " ")
    found = 1
    while found:
        line, found = ROUTE_SEGMENT.subn(lambda match: f"\x01{match[1] or match[2] or ''}\x02", line)

    def remark(match: re.Match) -> str:
        # Brackets holding nothing but paths list paths.
        words = re.split(r"[,\s]+", match[1].strip())
        return match[0] if all(word and _is_path(word, root) for word in words) else " "

    return REMARK.sub(remark, line).replace("(", " ").replace(")", " "), quoted


def _split_path(left: str, right: str, root: Path | None) -> bool:
    """Whether two words with only a space between them look like one path: the first stops short of a file
    name in a directory that is not there, and the second does not start where anything is."""
    if "/" not in left or left.endswith("/") or re.search(r"[*?\[]", left) or "." in left.rsplit("/", 1)[-1]:
        return False
    if right.startswith(("./", "*", "\x00")):
        return False
    if root is not None and ((root / left).exists() or (root / right).exists()):
        return False
    return "/" not in right or root is None or not (root / right).parent.is_dir()


def _words(chunk: str, root: Path | None) -> list[str]:
    """The words of one comma-free piece; words that together name something in the repository are one."""
    spans = [match.span() for match in re.finditer(r"\S+", chunk)]
    out = []
    i = 0
    while i < len(spans):
        last = i
        if root is not None:
            for j in range(len(spans) - 1, i, -1):
                joined = chunk[spans[i][0]:spans[j][1]]
                if "\x00" not in joined and (root / joined).exists():
                    last = j
                    break
        out.append(chunk[spans[i][0]:spans[last][1]])
        i = last + 1
    return out


def _globs(text: str, root: Path | None, prose: list[str], split: list[str]) -> list[str]:
    """Paths in a scope line. Backticked text is one path. Outside backticks a word is a path when it has `/`,
    `.` or a glob character, or names something in the repository; other words go to `prose`, and a path
    broken by a space to `split`, so the brief is refused, not silently cut."""
    out = []
    for line in text.splitlines():
        line, quoted = _protect(line, root)
        for chunk in line.split(","):
            previous = ""
            for word in _words(chunk, root):
                word = word.replace("\x01", "(").replace("\x02", ")")
                if held := re.fullmatch(r"\x00(\d+)\x00", word):
                    path, previous = quoted[int(held[1])], ""
                    if path and path not in ("-", "*") and not path.startswith("<"):
                        out.append(path.removeprefix("./"))
                    continue
                if word in ("-", "*") or word.startswith("<"):
                    continue
                if not _is_path(word, root):
                    prose.append(word)
                elif previous and _split_path(previous, word, root):
                    split.append(f"{previous} {word}")
                else:
                    out.append(word.removeprefix("./"))
                previous = word
    return out


def parse_brief(text: str, prefix: str, root: Path | None = None) -> tuple[dict, list[str]]:
    """Read a builder prompt. Returns (record fields, problems); any problem means do not dispatch."""
    found = sections(text)
    problems = [f"section `## {name.capitalize()}` is missing or empty" for name in REQUIRED_SECTIONS
                if not found.get(name)]
    title = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), "")
    branch = (re.split(r"[,\s]", found.get("branch", "").replace("`", "").strip(), maxsplit=1) or [""])[0]
    if branch and not branch.startswith(prefix):
        problems.append(f"branch `{branch}` does not start with `{prefix}`, so it would not be checked as a slice")
    named = re.search(r"\bfrom\s+origin/([^\s,;()]+)", found.get("branch", "").replace("`", ""), re.I)
    scope_in: list[str] = []
    scope_out: list[str] = []
    words: dict[str, list[str]] = {"In:": [], "Gate files:": []}
    splits: dict[str, list[str]] = {"In:": [], "Gate files:": []}
    target = None
    for line in found.get("scope", "").splitlines():
        label = re.match(r"^\s*(in|out)\s*:\s*(.*)$", line, re.I)
        if label:
            target = scope_in if label[1].lower() == "in" else scope_out
            text = label[2]
        elif target is not None and line.strip():
            text = line.lstrip(" -*")
        else:
            continue
        if target is scope_in:
            target.extend(_globs(text, root, words["In:"], splits["In:"]))
        elif text.strip():
            target.append(text.strip())  # prose by design: recorded as written, never enforced
    if found.get("scope") and not scope_in:
        problems.append("`## Scope` has no `In:` paths; name the files or directories the slice may change")
    done = [match[1].strip() for match in re.finditer(r"^\s*(?:\d+[.)]|[-*])\s+(.+)$", found.get("done means", ""), re.M)]
    if found.get("done means") and not done:
        problems.append("`## Done means` must be a numbered list: one checkable end state per line")
    vague = [item for item in done if re.fullmatch(r"(it )?(works|done|complete[sd]?|tests? pass(es)?)\W*", item, re.I)]
    if vague:
        problems.append(f"`Done means` item is not checkable: `{vague[0]}`; say what is observable and how")
    gate_files = _globs(found.get("gate files", ""), root, words["Gate files:"], splits["Gate files:"])
    for kind, bad in words.items():
        where = "`## Gate files`" if kind == "Gate files:" else f"`## Scope` `{kind}`"
        if bad:
            problems.append(f"{where} holds words that are not paths: {', '.join(bad)}; put prose elsewhere in the "
                            "brief (a path that does not exist yet needs `/` or an extension, e.g. `./LICENSE`; put "
                            "a path with a space or brackets between backticks)")
        if splits[kind]:
            problems.append(f"{where} holds a path with a space outside backticks: {', '.join(splits[kind])}; put it "
                            "between backticks, or separate two paths with a comma")
    fields = {"title": title, "branch": branch, "base": named[1].rstrip(".:") if named else "",
              "scope_in": scope_in, "scope_out": scope_out, "done": done,
              "gate_files": gate_files}
    return fields, problems


def glob_match(parts: list[str], pattern: list[str]) -> bool:
    """Segment-wise glob: `*`, `?` and `[...]` stay inside one segment; a `**` segment spans zero or more. A segment
    also matches itself, so a route directory such as `[id]` is found."""
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(glob_match(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
    return (bool(parts) and (parts[0] == pattern[0] or fnmatch.fnmatch(parts[0], pattern[0]))
            and glob_match(parts[1:], pattern[1:]))


def in_scope(path: str, globs: list[str]) -> bool:
    for glob in globs:
        bare = glob.rstrip("/")
        if path == bare or path.startswith(bare + "/") or glob_match(path.split("/"), bare.split("/")):
            return True
    return False


def approved_gate(path: str, record: dict) -> bool:
    """A protected path the owner approved for this slice in its brief's `## Gate files`: the exact
    path, or a glob that stays inside path segments (no directory prefix covers what is under it)."""
    return any(glob_match(path.split("/"), glob.split("/")) for glob in record.get("gate_files") or [])


SLOP_TIMEOUT_S = 900  # the slop checks verify runs; a hung one must fail the verify, not hold it forever


def slop_failures(tree: Path, base: str, slop_args: list[str], record: dict, notes: list[str]) -> list[str]:
    """The slop checks, with `gate-tampered` passed on the paths the brief's `## Gate files` lists.
    Each one passed becomes a note, so an approved gate change is never silent, and so does each
    function-growth warning, which fails nothing."""
    try:
        result = subprocess.run([sys.executable, str(SLOP), "check", "--base", base, "--json", *slop_args], cwd=tree,
                                capture_output=True, text=True, timeout=SLOP_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return [f"slop checks: timed out after {SLOP_TIMEOUT_S} s"]
    try:
        findings = json.loads(result.stdout)
    except json.JSONDecodeError:
        findings = None
    if result.returncode not in (0, 1) or not isinstance(findings, list):
        return ["slop checks: " + (result.stdout.strip() or result.stderr.strip() or "no output")[:1500]]
    blocking = []
    for finding in findings:
        where = f"{finding.get('file')}:{finding.get('line')} {finding.get('msg')}"
        if finding.get("sev") != "block":
            if finding.get("rule") == "function-growth":
                notes.append(f"function-growth: {where}")
            continue
        if finding.get("rule") == "gate-tampered" and approved_gate(finding.get("file", ""), record):
            notes.append(f"owner-approved gate change: {finding['file']}")
            continue
        blocking.append(f"{finding.get('file')}:{finding.get('line')}  [{finding.get('rule')}] {finding.get('msg')}"  # as slop prints it
                        + (f"  -> {finding['hint']}" if finding.get("hint") else ""))
    return [f"slop checks: {line}" for line in blocking]


def outside_scope(record: dict, changed: list[str]) -> list[str]:
    """Changed paths the slice was not given. No scope recorded means nothing to hold it to."""
    globs = record.get("scope_in") or []
    return [path for path in changed if not in_scope(path, globs)] if globs else []


def attribution_failures(cwd: Path, base: str, head: str) -> list[str]:
    """One failure per line in a commit message of base..head that attributes the work to Claude."""
    code, out = git_out(["log", "--format=%H%x00%B%x1e", f"{base}..{head}"], cwd)
    if code != 0:
        return [f"attribution: could not read the commit messages of {base}..{head}"]
    failures = []
    for entry in out.split("\x1e"):
        sha, _, message = entry.strip().partition("\x00")
        failures += [f"attribution: {sha[:9]} {line}" for line in attribution_lines(message)]
    if failures:
        failures.append(f"attribution: commit messages carry no Claude attribution. Redo these commits without "
                        f"those lines on a fresh branch from {base}, or set `[rules] no_attribution = false`")
    return failures


BAD_SUBJECTS = {"wip", "fix", "fixes", "update", "updates", "changes", "misc", "tmp", "temp", "test", "tests",
                "cleanup", "review fixes", "address review"}
FIXUP_PREFIXES = ("fixup!", "squash!", "amend!")
TYPE_PREFIX = re.compile(r"[a-z]+(\([^)]*\))?!?: (?=\s*\S)")  # `feat: `, `fix(api)!: `, `npm: `


def commit_settings(config: dict) -> tuple[bool, int, bool]:
    """`[commits] check`, `subject_max` and `body`. ConfigError when a key has the wrong type."""
    commits = config.get("commits", {})
    if not isinstance(commits, dict):
        raise ConfigError("[commits] must be a table")
    for key in ("check", "body"):
        if not isinstance(commits.get(key, True), bool):
            raise ConfigError(f"[commits].{key} must be true or false, got {commits[key]!r}")
    subject_max = commits.get("subject_max", 72)
    if isinstance(subject_max, bool) or not isinstance(subject_max, int) or subject_max < 20:
        raise ConfigError(f"[commits].subject_max must be a whole number of at least 20, got {subject_max!r}")
    return commits.get("check", True), subject_max, commits.get("body", False)


def commit_problem(subject: str, body: str, trailers: str, subject_max: int, need_body: bool) -> str | None:
    """What is wrong with one commit message, or None."""
    if not subject:
        return "empty subject"
    if len(subject) > subject_max:
        return f"subject is {len(subject)} characters, over {subject_max}"
    if subject.endswith("."):
        return "subject ends with a period"
    typed = TYPE_PREFIX.match(subject)
    inner_capital = any(char.isupper() for char in subject.split()[0][1:])  # `iOS`, `macOS`
    if not (typed or inner_capital or subject[0].isupper() or subject[0].isdigit() or subject[0] == "`"):
        return "subject does not start with a capital letter"
    for said in (subject, subject[typed.end():] if typed else subject):
        said = said.strip().lower()
        if said.startswith(FIXUP_PREFIXES) or said.rstrip(" .!:;,") in BAD_SUBJECTS:
            return "subject says nothing about the change"
    if need_body:
        in_trailers = {line.strip() for line in trailers.splitlines()}
        if not [line for line in body.splitlines() if line.strip() and line.strip() not in in_trailers]:
            return "no body explaining why"
    return None


def commit_failures(cwd: Path, base: str, head: str, subject_max: int, need_body: bool) -> list[str]:
    """One failure per non-merge commit of base..head whose message breaks the format."""
    code, out = git_out(["log", "--format=%H%x00%P%x00%s%x00%b%x00%(trailers)%x1e", f"{base}..{head}"], cwd)
    if code != 0:
        return [f"commit: could not read the commit messages of {base}..{head}"]
    failures = []
    for entry in out.split("\x1e"):
        if not entry.strip():
            continue
        sha, parents, subject, body, trailers = (entry.lstrip("\n").split("\x00") + [""] * 5)[:5]
        if len(parents.split()) > 1:
            continue
        if problem := commit_problem(subject.strip(), body, trailers, subject_max, need_body):
            failures.append(f'commit {sha[:9]}: {problem}: "{subject.strip()}"')
    if failures:
        failures.append(f"commit: do not rewrite pushed commits. Make the same changes with good messages on a new "
                        f"branch from {base}, or the owner sets `[commits] check = false`")
    return failures


def overlapping(record: dict, others: list[dict], tracked: list[str]) -> dict[str, list[str]]:
    """In-flight slices whose scope shares a path with `record`: tracked files both would touch, or
    the same glob spelled the same way (which also covers files neither has created yet)."""
    mine = {path for path in tracked if in_scope(path, record.get("scope_in") or [])}
    out: dict[str, list[str]] = {}
    for other in others:
        if other.get("branch") == record.get("branch") or other.get("status") not in OPEN:
            continue
        theirs = other.get("scope_in") or []
        shared = sorted(path for path in mine if in_scope(path, theirs))
        shared += sorted(set(theirs) & set(record.get("scope_in") or []) - set(shared))
        if shared:
            out[other["branch"]] = shared
    return out


MAX_SCOPE_FILES = 12


def scope_size(globs: list[str], tracked: list[str]) -> int:
    """Distinct files `Scope In` covers: tracked files each entry matches, once however many entries match
    them; a plain path that does not exist yet counts as one; a glob matching nothing counts none. A segment
    that is all `[...]` is a route directory in a plain path."""
    files: set[str] = set()
    for glob in globs:
        matched = [path for path in tracked if in_scope(path, [glob])]
        plain = not re.search(r"[*?\[]", re.sub(r"(?<![^/])\[[^\]/]*\](?![^/])", "", glob))
        files.update(matched or ([glob.rstrip("/")] if plain else []))
    return len(files)


def last_review(record: dict) -> dict:
    reviews = record.get("reviews") or []
    return reviews[-1] if reviews else {}


def must_fix_rounds(record: dict) -> int:
    """Blocking verdicts on distinct commits: how often review sent this slice back."""
    return len({review.get("sha") for review in record.get("reviews") or [] if review.get("verdict") == "must-fix"})


def merge_blockers(record: dict, head: str, need: list[str]) -> list[str]:
    """Why this slice is not proven ready at commit `head`. Empty means ready."""
    problems = []
    verify = record.get("verify") or {}
    if "verify" in need:
        if not verify:
            problems.append(f"not verified: run `nonslop slice verify {record.get('branch', '<branch>')}`")
        elif verify.get("sha") != head:
            problems.append(f"verified at {str(verify.get('sha'))[:9]}, but the head is now {head[:9]}: verify again")
        elif not verify.get("ok"):
            problems.append("the last verify failed: " + "; ".join(verify.get("failures", []))[:300])
    review = last_review(record)
    if "review" in need:
        if not review:
            problems.append("no review recorded: review it, then `nonslop slice review <branch> <verdict>`")
        elif review.get("sha") != head:
            problems.append(f"reviewed at {str(review.get('sha'))[:9]}, but the head is now {head[:9]}: review again")
        elif review.get("verdict") == "must-fix":
            problems.append("the last review verdict is must-fix")
    return problems


def unsaved(tree: Path, pr: dict | None = None, timeout: int = 20) -> list[str]:
    """What a worktree holds that is nowhere else: `DIRTY` (uncommitted changes), `UNPUSHED` (commits
    on no remote), `UNREADABLE` (git could not say). Commits on no remote are saved when `pr` is the
    branch's merged or closed pull request and HEAD is its head commit or an ancestor of it: a squash
    merge deletes the remote branch, but the pull request still holds those commits."""
    code, changes = git_out(["status", "--porcelain"], tree, timeout)
    if code != 0:
        return ["UNREADABLE"]
    out = ["DIRTY"] if changes else []
    if pushed := unpushed(tree, "HEAD", pr, timeout):
        out.append(pushed)
    return out


def untracked_only(tree: Path, timeout: int = 20) -> list[str]:
    """The untracked paths, as `git status` names them, when they are a worktree's only uncommitted
    changes; [] otherwise. They still count as unsaved: this only tells build leftovers apart."""
    code, changes = git_out(["status", "--porcelain"], tree, timeout)
    lines = changes.splitlines()
    if code != 0 or not lines or not all(line.startswith("?? ") for line in lines):
        return []
    return [line[3:] for line in lines]


def unpushed(cwd: Path, rev: str, pr: dict | None = None, timeout: int = 20) -> str:
    """`UNPUSHED` when `rev` has commits on no remote that `pr` does not hold, `UNREADABLE` when git
    could not say, "" when every commit is saved."""
    code, commits = git_out(["log", "--oneline", rev, "--not", "--remotes", "-n", "1"], cwd, timeout)
    if code != 0:
        return "UNREADABLE"
    return "UNPUSHED" if commits and not pr_holds(cwd, rev, pr, timeout) else ""


def pr_holds(cwd: Path, rev: str, pr: dict | None, timeout: int = 20) -> bool:
    """Whether `rev` is the head commit of a merged or closed `pr`, or an ancestor of it."""
    if not pr or pr.get("state") not in ("MERGED", "CLOSED") or not pr.get("headRefOid"):
        return False
    head = git_out(["rev-parse", "--verify", "-q", f"{rev}^{{commit}}"], cwd, timeout)[1]
    return bool(head) and (head == pr["headRefOid"] or
                           git_out(["merge-base", "--is-ancestor", head, pr["headRefOid"]], cwd, timeout)[0] == 0)


# ---------------------------------------------------------------- scratch

# Written into an agent's scratch when the agent stops; `nonslop clean --apply` then removes that scratch.
FINISHED = ".nonslop-finished"
AGENT_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
RESERVED = ("nonslop", "main")  # the hooks' state dir and the main session's scratch


def scratch_relative(config: dict) -> str:
    return str(config.get("env", {}).get("scratch", ".claude/tmp")).strip("/")


def scratch_setting_error(config: dict, top: Path) -> str:
    """Why `[env] scratch` may not be what `scratch rm` and `clean` delete under, in the checkout `top`:
    empty, `.`, `..` in it, absolute, or a directory the project tracks files under. "" when it may."""
    raw = str(config.get("env", {}).get("scratch", ".claude/tmp"))
    parts = Path(raw).parts
    if os.path.isabs(raw) or raw.startswith("~"):
        return f"`[env] scratch = {raw!r}` is absolute; it must be a directory inside the checkout"
    if not parts or all(part == "." for part in parts) or ".." in parts:
        return f"`[env] scratch = {raw!r}` is the checkout or above it, not a directory inside it"
    # git keeps its own data under `.git`, which `ls-files` never lists; it matches the name without
    # regard to case, trailing dots or spaces, and as the short name `git~1`
    if any(part.lower().rstrip(". ") in (".git", "git~1") for part in parts):
        return f"`[env] scratch = {raw!r}` is git's own data, not scratch"
    code, out = git_out(["ls-files", "-z", "--", raw.strip("/")], top)
    if code != 0:
        return f"could not check whether the project tracks files under `[env] scratch = {raw!r}`"
    if out:
        return f"the project tracks files under `[env] scratch = {raw!r}`, so it is not scratch"
    return ""


def scratch_root(config: dict, cwd: Path) -> Path:
    """The main checkout's scratch directory, which holds every agent's scratch and nonslop's own state (`nonslop/`)."""
    return state_dir(config, cwd).parent


def agent_scratch(config: dict, cwd: Path, agent_id: str) -> Path | None:
    """`<scratch root>/<agent id>/`, or `main/` for the main session (no agent id); None for an id that
    is not a plain name."""
    if not agent_id:
        return scratch_root(config, cwd) / "main"
    if not AGENT_ID.fullmatch(agent_id) or agent_id in RESERVED:
        return None
    return scratch_root(config, cwd) / agent_id


def symlink_on_way(start: Path, parts: tuple[str, ...]) -> Path | None:
    """The first of `parts`, walked from `start` as the kernel walks a path (`..` included), that is a
    symlink; None when none is. `start` itself is not checked."""
    current = start
    for part in parts:
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            return current
    return None


def linked_root(top: Path, relative: str) -> Path | None:
    """The symlink, if any, among the components of the scratch root below the checkout `top`."""
    return symlink_on_way(top, Path(relative).parts)


def scratch_target(raw: str, cwd: Path, roots: list[tuple[Path, str]]) -> tuple[Path | None, str]:
    """What `nonslop scratch rm <raw>` deletes, `raw` read against `cwd`: (path, "") when it may go,
    (None, "") when nothing is there, (None, why) when it is refused. `roots` are (checkout top, scratch
    relative to it). Refused: a symlinked scratch root; a path outside every scratch root, a root itself,
    or nonslop's state in it; a symlink in any component of the path, or anywhere in the tree below it."""
    for top, relative in roots:
        if link := linked_root(top, relative):
            return None, f"the scratch directory goes through the symlink `{link}`, so nothing in it is deleted"
    absolute = os.path.isabs(raw)
    path = Path(raw) if absolute else cwd / raw
    parts = Path(raw).parts[1:] if absolute else Path(raw).parts
    if link := symlink_on_way(Path(path.anchor) if absolute else cwd, parts):
        return None, f"`{link}` on the way is a symlink"
    # no symlink on the way from a real start: the normalized path is the real one
    resolved = Path(os.path.normpath(path))
    inside_root = False
    for top, relative in roots:
        root = Path(os.path.realpath(top)) / relative
        if same_file(resolved, root):
            return None, "is the scratch directory itself"
        state = root / "nonslop"
        if same_file(resolved, state) or any(same_file(parent, state) for parent in resolved.parents):
            return None, "is nonslop's own state, written only by the hooks"
        inside_root = inside_root or any(same_file(parent, root) for parent in resolved.parents)
    if not inside_root:
        return None, f"is outside the scratch directory ({', '.join(f'`{top / relative}`' for top, relative in roots)})"
    if not os.path.lexists(resolved):
        return None, ""
    if why := symlink_below(resolved):
        return None, why
    return resolved, ""


def same_file(a: Path, b: Path) -> bool:
    """Whether `a` and `b` are one directory entry: by identity where both exist, so a case-insensitive
    file system cannot hide the scratch root behind another spelling; else by the path."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return a == b


def symlink_below(path: Path) -> str:
    """Why the tree at `path` may not be deleted: a symlink in it, or a folder that cannot be read; "" for none."""
    stack = [path] if path.is_dir() else []
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        return f"`{entry.path}` inside it is a symlink"
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError as error:
            return f"could not read `{folder}`: {error.strerror or error}"
    return ""


def remove_scratch(path: Path) -> str:
    """Delete a file or tree that scratch_target let through: "" on success, else why it failed.
    The path is opened one directory at a time from `/` without following symlinks, and the last entry is
    deleted relative to its parent's descriptor, so a symlink swapped in after the check fails the open
    instead of being followed. rmtree with a dir_fd does not follow symlinks below it either."""
    if not path.is_absolute() or len(path.parts) < 2:
        return "not an absolute path below the file system root"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        parent = os.open(path.anchor, flags)
    except OSError as error:
        return str(error.strerror or error)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        if stat.S_ISDIR(os.lstat(path.name, dir_fd=parent).st_mode):
            shutil.rmtree(path.name, dir_fd=parent)
        else:
            os.unlink(path.name, dir_fd=parent)
    except OSError as error:
        return str(error.strerror or error)
    finally:
        os.close(parent)
    return ""


def finished_scratch(root: Path) -> list[Path]:
    """The agents' scratch dirs in `root` whose agent has stopped."""
    return sorted(marker.parent for marker in root.glob(f"*/{FINISHED}"))


def scratch_failures(cwd: Path, base: str, head: str, relative: str) -> list[str]:
    """One failure when base..head adds or changes a file under the scratch directory `relative`.
    A file deleted from it, or one already tracked and left alone, is not counted."""
    code, out = git_out(["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", "--diff-filter=d",
                         f"{base}..{head}", "--", relative], cwd)
    if code != 0:
        return [f"could not list the branch's files under the scratch directory `{relative}/`"]
    if not (files := out.splitlines()):
        return []
    return [(f"adds or changes files under the scratch directory `{relative}/`, which stays out of git: "
             f"{', '.join(files[:8])}")]
