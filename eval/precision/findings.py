#!/usr/bin/env python3
"""Step 4: run one version of the slop checks on every linked pull request.

  python3 findings.py --linked DIR --slop PATH/slop.py --out FILE.jsonl --work DIR [--tools DIR] [--jobs 2]

Each pull request is checked out in the state step 3 chose, and `slop.py check --base BASE --json` runs there.
Only ruff and ast-grep are allowed as outside tools: they read code and do not run it. A state that brings
its own node_modules, slop rules or nonslop settings is skipped, because those could start a program or
change the checks. Without network (`unshare -rn`) where the system has that command.
OUT is resumable: pull requests already in it are not run again.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from history import git, patient

UNSAFE = re.compile(r"(^|/)node_modules/|^\.slop/|^\.slop\.toml$|^\.nonslop\.toml$")


def workdir(bare: str, folder: Path) -> Path:
    """A checkout that borrows the bare clone's objects."""
    if not (folder / ".git").is_dir():
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        (folder / ".git" / "objects" / "info" / "alternates").write_text(f"{bare}/objects\n")
    return folder


def check(d: dict, a: argparse.Namespace, done: set[tuple[str, int]]) -> list[dict]:
    out = []
    todo = [r for r in d["prs"] if (d["repo"], r["number"]) not in done]
    if not todo:
        return out
    work = workdir(d["clone"], a.work / d["repo"].replace("/", "__"))
    env = {"PATH": os.pathsep.join([*map(str, a.tools), "/usr/bin", "/bin"]), "HOME": str(a.work),
           "SLOP_ONLY_TOOLS": "ruff,ast-grep", "GIT_CONFIG_NOSYSTEM": "1", "RAYON_NUM_THREADS": "1"}
    alone = ["unshare", "-rn"] if a.isolate else []
    for r in todo:
        row = {"repo": d["repo"], "number": r["number"]}
        out.append(row)
        names = git(work, "ls-tree", "-r", "--name-only", r["state"])
        if names is None or any(UNSAFE.search(n) for n in names.splitlines()):
            row["skipped"] = "brings its own tools or settings"
            continue
        if git(work, "checkout", "-q", "--force", "--detach", r["state"], timeout=120) is None:
            row["skipped"] = "checkout failed"
            continue
        start = time.time()
        try:
            p = patient(subprocess.run,
                        [*alone, sys.executable, "-I", str(a.slop), "check", "--base", r["base"], "--json"],
                        cwd=work, env=env, capture_output=True, text=True, errors="replace", timeout=300)
            row["findings"] = json.loads(p.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            row["skipped"] = type(e).__name__
            continue
        row["seconds"] = round(time.time() - start, 2)
        if p.stderr.strip():
            row["stderr"] = p.stderr.strip()[-300:]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--linked", type=Path, required=True)
    ap.add_argument("--slop", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--tools", type=Path, action="append", default=[], help="folder with ruff or ast-grep")
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    a.slop, a.work = a.slop.resolve(), a.work.resolve()
    a.isolate = bool(shutil.which("unshare")) and subprocess.run(["unshare", "-rn", "true"], check=False).returncode == 0
    done = set()
    if a.out.exists():
        done = {(r["repo"], r["number"]) for r in map(json.loads, a.out.read_text().splitlines())}
    files = sorted(a.linked.glob("*.json"))
    with ThreadPoolExecutor(a.jobs) as ex, a.out.open("a") as fh:
        for rows in ex.map(lambda f: check(json.loads(f.read_text()), a, done), files):
            for r in rows:
                fh.write(json.dumps(r) + "\n")
            fh.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
