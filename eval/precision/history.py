#!/usr/bin/env python3
"""Step 3: link what an AI pull request added to what happened to those lines afterwards.

  python3 history.py --corpus DIR --out DIR [--repos 90] [--prs 20] [--jobs 2] [--max-gb 3.5]

For each pull request it finds the state the first reviewer saw (or the final state when nobody commented)
and records, for every line that state added, whether it was changed:
  r  while the pull request was still open, after the first review comment
  f  within 60 days of the merge, by a commit whose subject says it fixes something
  c  within 60 days of the merge, by another commit
  g  gone with a large removal or a deleted file, which says nothing about the line
A line that is not listed was kept. `commented` holds the lines a reviewer commented on.

Reads repositories with git only: bare clones, no hooks, nothing from them is run. OUT must be outside the
repository. Repositories over --max-mb are skipped; the choice is random with a fixed seed.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DAYS = 60
LARGE = 40  # a hunk that removes more lines than this is a rewrite or a removal, not a fix of one line
# share of the chosen repositories per language
MIX = {"Python": .32, "TypeScript": .28, "Go": .12, "Rust": .12, "JavaScript": .08, "Java": .04, "Kotlin": .04}
FIX = re.compile(r"\b(fix(e[sd])?|bug(fix)?s?|hotfix|correct(s|ed|ly)?|regress\w*|broken|crash\w*|wrong|repair|"
                 r"address(es)?|missing|prevent|avoid|leak|race|harden|revert)\b", re.I)
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_OPTIONAL_LOCKS": "0"}
SAFE = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.quotePath=false", "-c", "core.symlinks=false",
        "-c", "protocol.file.allow=never", "-c", "gc.auto=0"]
DELETED = [(1, 10**9, 0, 0)]


def patient(start, *args, **kwargs):
    """Start a process, waiting when a busy machine has none left (EAGAIN) instead of losing a long run."""
    for wait in (1, 5, 20, 60, 120):
        try:
            return start(*args, **kwargs)
        except BlockingIOError:
            time.sleep(wait)
    return start(*args, **kwargs)


def git(repo: Path, *args: str, timeout: int = 60) -> str | None:
    try:
        r = patient(subprocess.run, [*SAFE, "-C", str(repo), *args], capture_output=True, text=True,
                    errors="replace", timeout=timeout, env=ENV)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout if r.returncode == 0 else None


def folder_mb(p: Path) -> float:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6


def clone(repo: str, target: Path, max_mb: float, seconds: int = 180) -> bool:
    """Bare clone of the default branch, stopped when it grows over max_mb."""
    if (target / "HEAD").exists():
        return True
    part = target.with_name(target.name + ".part")
    if part.exists():
        return False  # an earlier run stopped here
    p = patient(subprocess.Popen, [*SAFE, "clone", "-q", "--bare", "--single-branch", "--no-tags",
                                   f"https://github.com/{repo}.git", str(part)], env=ENV,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.time() + seconds
    while p.poll() is None:
        time.sleep(0.5)
        try:
            big = folder_mb(part) > max_mb
        except OSError:  # git renames its temporary files while we look
            continue
        if big or time.time() > end:
            p.terminate()
            p.wait()
            return False
    if p.returncode != 0:
        return False
    part.rename(target)
    return True


def hunks(diff: str) -> dict[str, list[tuple[int, int, int, int]]]:
    """{old path: [(old start, old count, new start, new count)]}; a deleted file maps to DELETED."""
    out: dict[str, list] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            path = None
        elif path is None and line.startswith("--- a/"):
            path = line[6:].removesuffix("\t")
            out[path] = []
        elif line == "+++ /dev/null" and path and not out[path]:
            out[path] = DELETED
        elif path and out[path] is not DELETED and (m := HUNK.match(line)):
            a, b, c, d = (int(x) if x else 1 for x in m.groups())
            out[path].append((a, b, c, d))
    return out


def step(lines: dict[int, int], hs: list[tuple[int, int, int, int]]) -> tuple[dict[int, int], dict[int, int]]:
    """Carry {current line: first line number} over one diff. Returns the survivors and {first line: hunk size}."""
    kept, hit = {}, {}
    for now, first in lines.items():
        shift = 0
        for a, b, _, d in hs:
            if a <= now < a + b:
                hit[first] = b
                break
            if (a + b if b else a + 1) <= now:
                shift += d - b
        else:
            kept[now + shift] = first
    return kept, hit


def comment_line(hunk: str) -> int | None:
    """The new-file line a review comment sits on: the last line of its diff hunk."""
    rows = hunk.splitlines()
    m = HUNK.match(rows[0]) if rows else None
    if not m or rows[-1].startswith("-"):
        return None
    return int(m[3]) + sum(1 for r in rows[1:] if not r.startswith("-")) - 1


def landings(repo: Path) -> dict[int, tuple[str, int]]:
    """{pull request number: (commit on the default branch, time)}"""
    out = {}
    for line in (git(repo, "log", "--first-parent", "--format=%H%x09%ct%x09%s", "HEAD") or "").splitlines():
        sha, when, subject = line.split("\t", 2)
        m = re.match(r"Merge pull request #(\d+) ", subject) or re.search(r"\(#(\d+)\)\s*$", subject)
        if m:
            out[int(m[1])] = (sha, int(when))
    return out


def later_changes(repo: Path, landed: str, when: int, files: dict[str, dict[int, int]]) -> dict[str, dict[int, str]]:
    """What the default branch did to the lines in the days after the merge."""
    log = git(repo, "log", "--reverse", "--first-parent", "-m", "-p", "-w", "-U0", "--no-color", "--no-ext-diff",
              "--no-renames", f"--until={when + DAYS * 86400}", "--format=%x01%s", f"{landed}..HEAD", "--", *files,
              timeout=120)
    out: dict[str, dict[int, str]] = {p: {} for p in files}
    for entry in (log or "").split("\x01")[1:]:
        subject, _, diff = entry.partition("\n")
        for path, hs in hunks(diff).items():
            if path in files:
                files[path], hit = step(files[path], hs)
                for first, size in hit.items():
                    out[path][first] = "g" if size > LARGE else "f" if FIX.search(subject) else "c"
    return out


def earlier_fixes(repo: Path, base: str, when: int, paths: list[str]) -> dict[str, int]:
    """How often a fixing commit touched each file in the half year before: the trivial guess to beat."""
    log = git(repo, "log", "--no-renames", "--name-only", f"--since={when - 180 * 86400}", "--format=%x01%s", base,
              "--", *paths)
    out: dict[str, int] = {}
    for entry in (log or "").split("\x01")[1:]:
        subject, *names = entry.splitlines()
        if FIX.search(subject):
            for n in filter(None, names):
                out[n] = out.get(n, 0) + 1
    return out


def added_lines(diff: str) -> dict[str, set[int]]:
    added: dict[str, set[int]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            path = None
        elif path is None and line.startswith("+++ b/"):
            path = line[6:].removesuffix("\t")
        elif path and (m := HUNK.match(line)):
            start, n = int(m[3]), int(m[4] or 1)
            added.setdefault(path, set()).update(range(start, start + n))
    return added


def link(repo: Path, pr: dict, landed: str, when: int) -> dict | None:
    head = (git(repo, "rev-parse", "-q", "--verify", f"refs/pull/{pr['number']}/head") or "").strip()
    before = (git(repo, "rev-parse", "-q", "--verify", f"{landed}^1") or "").strip()
    if not head or not before:
        return None
    comments = sorted((c for c in pr["comments"] if c["commit"]), key=lambda c: c["at"])
    state = comments[0]["commit"] if comments else head
    if git(repo, "merge-base", "--is-ancestor", state, head) is None:
        return None  # the reviewed commit was rewritten away
    base = (git(repo, "merge-base", state, before) or "").strip()
    if not base:
        return None
    raw = ("diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames")
    added = {p: ns for p, ns in added_lines(git(repo, *raw, base, state) or "").items() if ns}
    if not 5 <= sum(map(len, added.values())) <= 3000 or len(added) > 60:
        return None
    lines = {p: {n: n for n in ns} for p, ns in added.items()}
    fate: dict[str, dict[int, str]] = {p: {} for p in added}
    for frm, to, code in ((state, head, "r"), (head, landed, "g")):
        changed = hunks(git(repo, *raw, "-w", frm, to, "--", *added) or "") if frm != to else {}
        for p, hs in changed.items():
            if p in lines:
                lines[p], hit = step(lines[p], hs)
                for first, size in hit.items():
                    fate[p][first] = "g" if size > LARGE else code
    for p, hit in later_changes(repo, landed, when, lines).items():
        fate[p].update(hit)
    commented: dict[str, list] = {}
    for c in comments:
        n = comment_line(c["hunk"])
        if c["commit"] == state and n in added.get(c["path"], ()):
            commented.setdefault(c["path"], []).append([n, c["bot"], c["body"][:600]])
    fixes_before = earlier_fixes(repo, base, when, list(added))
    return {"number": pr["number"], "agent": pr["agent"], "merged_at": pr["merged_at"], "base": base, "state": state,
            "reviewed": bool(comments), "added": {p: sorted(ns) for p, ns in added.items()},
            "fate": {p: v for p, v in fate.items() if v}, "commented": commented, "fixes_before": fixes_before}


def one_repo(f: Path, a: argparse.Namespace) -> dict | None:
    d = json.loads(f.read_text())
    target = a.out / "linked" / f.name
    if target.exists():
        return json.loads(target.read_text())
    bare = a.out / "clones" / (f.stem + ".git")
    if not clone(d["repo"], bare, a.max_mb):
        return None
    land = landings(bare)
    prs = [p for p in d["prs"] if p["number"] in land]
    rng = random.Random(d["repo"])
    rng.shuffle(prs)
    # reviewed pull requests say more about each line: up to half of the sample
    reviewed = [p for p in prs if any(c["commit"] for c in p["comments"])][:a.prs // 2]
    prs = reviewed + [p for p in prs if p not in reviewed][:a.prs - len(reviewed)]
    if len(prs) < 5:
        return None
    refs = [f"+refs/pull/{p['number']}/head:refs/pull/{p['number']}/head" for p in prs]
    git(bare, "fetch", "-q", "--no-tags", "origin", *refs, timeout=180)
    linked = [x for p in prs if (x := link(bare, p, *land[p["number"]]))]
    if len(linked) < 3:
        return None
    result = {"repo": d["repo"], "language": d["language"], "stars": d["stars"], "clone": str(bare), "prs": linked}
    target.write_text(json.dumps(result))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--repos", type=int, default=90)
    ap.add_argument("--prs", type=int, default=20, help="pull requests per repository")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--max-mb", type=float, default=80, help="skip a repository whose clone is larger")
    ap.add_argument("--max-gb", type=float, default=3.5, help="stop when all clones together reach this")
    ap.add_argument("--seed", default="1")
    a = ap.parse_args()
    for sub in ("clones", "linked"):
        (a.out / sub).mkdir(parents=True, exist_ok=True)
    pools: dict[str, list[Path]] = {}
    for f in sorted(a.corpus.glob("*.json")):
        d = json.loads(f.read_text())
        if len(d["prs"]) >= 8:
            pools.setdefault(d["language"], []).append(f)
    rng = random.Random(a.seed)
    done = 0
    for language, share in MIX.items():
        pool = pools.get(language, [])
        rng.shuffle(pool)
        want, got = max(1, round(a.repos * share)), 0
        with ThreadPoolExecutor(a.jobs) as ex:
            while pool and got < want:
                n = min(a.jobs, want - got)
                batch, pool = pool[:n], pool[n:]
                for f, r in zip(batch, ex.map(lambda f: one_repo(f, a), batch), strict=True):
                    got += r is not None
                    print(f"{language} {f.stem}: {len(r['prs']) if r else 'skipped'}", flush=True)
                if folder_mb(a.out / "clones") > a.max_gb * 1000:
                    print("clone budget reached")
                    return 0
        done += got
    print(f"{done} repositories linked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
