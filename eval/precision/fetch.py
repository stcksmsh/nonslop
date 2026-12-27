#!/usr/bin/env python3
"""Step 1: download the public AIDev tables and write one JSON file per candidate repository.

  python3 fetch.py --out DIR [--min-prs 15]

Needs pyarrow to read the tables, in a virtual environment of its own; nothing in the plugin uses it.
Data: https://huggingface.co/datasets/hao-li/AIDev (CC-BY-4.0). About 1 GB of tables; keep DIR outside
the repository. Nothing here is code from the collected repositories, only names, commit ids and comments.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

BASE = "https://huggingface.co/datasets/hao-li/AIDev/resolve/v5/"
TABLES = ("repository", "pull_request", "pr_commits", "pr_review_comments")
LANGUAGES = {"TypeScript", "JavaScript", "Python", "Go", "Rust", "Java", "Kotlin"}


def download(tables: Path) -> None:
    tables.mkdir(parents=True, exist_ok=True)
    for name in TABLES:
        target = tables / f"{name}.parquet"
        if target.exists():
            continue
        part = target.with_suffix(".part")
        print(f"downloading {name}", file=sys.stderr)
        urllib.request.urlretrieve(f"{BASE}{name}.parquet", part)
        part.rename(target)


def rows(path: Path, columns: list[str]):
    import pyarrow as pa
    import pyarrow.parquet as pq
    pa.set_cpu_count(2)
    for batch in pq.ParquetFile(path).iter_batches(20_000, columns=columns):
        yield from batch.to_pylist()


def candidates(tables: Path, min_prs: int) -> dict[int, dict]:
    """{pull request id: record} of the merged pull requests in repositories that have enough of them."""
    repos = {r["id"]: r for r in rows(tables / "repository.parquet", ["id", "full_name", "language", "stars", "is_forked"])
             if r["language"] in LANGUAGES and not r["is_forked"]}
    by_repo = defaultdict(list)
    for p in rows(tables / "pull_request.parquet",
                  ["id", "number", "title", "agent", "created_at", "merged_at", "repo_id"]):
        if p["merged_at"] and p["repo_id"] in repos:
            by_repo[p["repo_id"]].append(p)
    out = {}
    for rid, prs in by_repo.items():
        if len(prs) >= min_prs:
            for p in prs:
                out[p["id"]] = {**{k: p[k] for k in ("number", "title", "agent", "created_at", "merged_at")},
                                "repo": repos[rid]["full_name"], "language": repos[rid]["language"],
                                "stars": repos[rid]["stars"], "commits": [], "comments": []}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tables", type=Path, help="where the tables are or go (default: OUT/tables)")
    ap.add_argument("--min-prs", type=int, default=15)
    a = ap.parse_args()
    tables = a.tables or a.out / "tables"
    download(tables)
    prs = candidates(tables, a.min_prs)
    for c in rows(tables / "pr_commits.parquet", ["sha", "pr_id", "message"]):
        if c["pr_id"] in prs:
            prs[c["pr_id"]]["commits"].append({"sha": c["sha"], "subject": (c["message"] or "").split("\n")[0][:200]})
    by_url = {(p["repo"].lower(), p["number"]): p for p in prs.values()}
    for c in rows(tables / "pr_review_comments.parquet",
                  ["pull_request_url", "path", "diff_hunk", "original_commit_id", "body", "user_type", "created_at",
                   "in_reply_to_id"]):
        owner, name, _, number = c["pull_request_url"].rsplit("/", 4)[1:]
        p = by_url.get((f"{owner}/{name}".lower(), int(number)))
        if p and not c["in_reply_to_id"]:
            p["comments"].append({"path": c["path"], "commit": c["original_commit_id"], "hunk": c["diff_hunk"] or "",
                                  "body": (c["body"] or "")[:1500], "bot": c["user_type"] == "Bot",
                                  "at": c["created_at"]})
    corpus = a.out / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    grouped = defaultdict(list)
    for p in prs.values():
        grouped[p["repo"]].append(p)
    for repo, items in grouped.items():
        head = {k: items[0][k] for k in ("repo", "language", "stars")}
        for p in items:
            for k in head:
                p.pop(k)
        items.sort(key=lambda p: p["merged_at"])
        (corpus / (repo.replace("/", "__") + ".json")).write_text(json.dumps({**head, "prs": items}))
    print(f"{len(grouped)} repositories, {len(prs)} pull requests in {corpus}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
