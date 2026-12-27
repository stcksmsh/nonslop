#!/usr/bin/env python3
"""Step 2: set aside whole repositories and the newest months before any tuning.

  python3 seal.py split --corpus DIR --open DIR --sealed DIR [--share 0.4] [--months 2]
  python3 seal.py verify --sealed DIR

Run `split` once, by someone who does not tune the checks. It draws the split from a random salt that
stays in the sealed folder, MOVES the corpus files, and prints only counts and a checksum. The open
folder holds nothing about the sealed repositories, not even their names. From an open repository, the
pull requests merged in the newest months are sealed as well.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
from pathlib import Path


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(folder.rglob("*.json")):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def newest_months(files: list[Path], months: int) -> str:
    """The first day, as YYYY-MM, of the newest `months` months that hold at least 1% of the pull requests."""
    count: dict[str, int] = {}
    for f in files:
        for p in json.loads(f.read_text())["prs"]:
            count[p["merged_at"][:7]] = count.get(p["merged_at"][:7], 0) + 1
    total = sum(count.values())
    return sorted(m for m, n in count.items() if n >= total / 100)[-months]


def split(corpus: Path, open_dir: Path, sealed: Path, share: float, months: int) -> int:
    if sealed.exists() and any(sealed.iterdir()):
        print("refused: the sealed folder is not empty; a seal is made once", file=sys.stderr)
        return 1
    files = []
    for f in sorted(corpus.glob("*.json")):
        if any(not p["merged_at"] for p in json.loads(f.read_text())["prs"]):
            print(f"refused: {f.name} has a pull request without a merge date; nothing was moved", file=sys.stderr)
            return 1
        if json.loads(f.read_text())["prs"]:
            files.append(f)  # one without pull requests stays where it is
    if not files:
        print("refused: the corpus holds no pull requests", file=sys.stderr)
        return 1
    salt = secrets.token_hex(16)
    cutoff = newest_months(files, months)
    for d in (open_dir, sealed / "repos", sealed / "months"):
        d.mkdir(parents=True, exist_ok=True)
    ranked = sorted(files, key=lambda f: hashlib.sha256((salt + f.name).encode()).hexdigest())
    n = round(len(ranked) * share)
    counts = [0, 0, 0]
    for f in ranked[:n]:
        counts[0] += len(json.loads(f.read_text())["prs"])
        f.rename(sealed / "repos" / f.name)
    for f in ranked[n:]:
        d = json.loads(f.read_text())
        old = [p for p in d["prs"] if p["merged_at"][:7] < cutoff]
        new = [p for p in d["prs"] if p["merged_at"][:7] >= cutoff]
        counts[1] += len(new)
        counts[2] += len(old)
        if new:
            (sealed / "months" / f.name).write_text(json.dumps({**d, "prs": new}))
        if old:
            (open_dir / f.name).write_text(json.dumps({**d, "prs": old}))
        f.unlink()
    (sealed / "SALT").write_text(salt)
    checksum = digest(sealed)
    (sealed / "SHA256").write_text(checksum)
    print(f"sealed: {n} whole repositories ({counts[0]} pull requests) and {counts[1]} pull requests merged from "
          f"{cutoff} on; open: {len(ranked) - n} repositories, {counts[2]} pull requests\nsha256 {checksum}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("split", "verify"))
    ap.add_argument("--corpus", type=Path)
    ap.add_argument("--open", type=Path)
    ap.add_argument("--sealed", type=Path, required=True)
    ap.add_argument("--share", type=float, default=0.4)
    ap.add_argument("--months", type=int, default=2)
    a = ap.parse_args()
    if a.action == "split":
        if not a.corpus or not a.open:
            ap.error("split needs --corpus and --open")
        return split(a.corpus, a.open, a.sealed, a.share, a.months)
    same = digest(a.sealed) == (a.sealed / "SHA256").read_text()
    print("unchanged" if same else "CHANGED since it was sealed")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
