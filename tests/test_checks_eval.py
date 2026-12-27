#!/usr/bin/env python3
"""The measuring scripts in eval/precision: sealing, following lines through history, scoring, blind labels."""
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from harness import ROOT, run

sys.path.insert(0, str(ROOT / "eval" / "precision"))
import history
import label
import score
import seal

results = [0, 0]


def check(what: str, ok: bool, detail: object = "") -> None:
    results[not ok] += 1
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f": {detail}"))


def quiet(f, *args) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = f(*args)
    return code, out.getvalue()


def sealing(work: Path) -> None:
    corpus, opened, sealed = work / "corpus", work / "open", work / "sealed"
    corpus.mkdir()
    for i in range(10):
        prs = [{"number": m, "merged_at": f"2026-0{m}-03T00:00:00Z"} for m in range(1, 7)]
        (corpus / f"o__r{i}.json").write_text(json.dumps({"repo": f"o/r{i}", "prs": prs}))
    code, out = quiet(seal.split, corpus, opened, sealed, 0.4, 2)
    names = {f.name for f in opened.glob("*.json")}, {f.name for f in (sealed / "repos").glob("*.json")}
    check("seal: 4 of 10 repositories sealed whole, 6 open, none in both",
          (code, len(names[0]), len(names[1]), names[0] & names[1]) == (0, 6, 4, set()), out)
    months = {p["merged_at"][:7] for f in opened.glob("*.json") for p in json.loads(f.read_text())["prs"]}
    check("seal: the newest two months are not in the open part", max(months) == "2026-04", months)
    check("seal: the printed text names no sealed repository", not any(n[:-5] in out for n in names[1]), out)
    check("seal: a second split is refused", quiet(seal.split, corpus, opened, sealed, 0.4, 2)[0] == 1)
    check("seal: checksum holds", seal.digest(sealed) == (sealed / "SHA256").read_text())
    one = next((sealed / "months").glob("*.json"))
    one.write_text(one.read_text() + " ")
    check("seal: a changed file changes the checksum", seal.digest(sealed) != (sealed / "SHA256").read_text())


def git(repo: Path, *args: str, when: int = 1_760_000_000) -> str:
    date = f"{when} +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    who = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, subject: str, text: str, when: int) -> str:
    (repo / "a.py").write_text(text)
    git(repo, "add", "a.py")
    git(repo, "commit", "-qm", subject, when=when)
    return git(repo, "rev-parse", "HEAD")


def following(work: Path) -> dict:
    """A pull request that adds ten lines: one is changed in review, one by a fix, one by a feature, one too late."""
    repo, day, t = work / "repo", 86400, 1_760_000_000
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    lines = [f"v{n} = {n}" for n in range(1, 11)]

    def text(**changed: str) -> str:
        return "start = 0\n" + "".join(changed.get(x.split()[0], x) + "\n" for x in lines)

    commit(repo, "start", "start = 0\n", t)
    git(repo, "checkout", "-qb", "pr")
    state = commit(repo, "first try", text(), t + 60)
    reviewed = {"v2": "v2 = 22"}
    head = commit(repo, "after review", text(**reviewed), t + 120)
    git(repo, "update-ref", "refs/pull/7/head", head)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #7 from o/pr", "pr", when=t + 180)
    commit(repo, "Fix wrong v5", text(**reviewed, v5="v5 = 55"), t + 2 * day)
    commit(repo, "New colours", text(**reviewed, v5="v5 = 55", v8="v8 = 88"), t + 3 * day)
    commit(repo, "Fix v10", text(**reviewed, v5="v5 = 55", v8="v8 = 88", v10="v10 = 0"), t + 90 * day)
    landed = history.landings(repo)
    pr = {"number": 7, "agent": "x", "merged_at": "2025-10-09T00:00:00Z",
          "comments": [{"commit": state, "at": "1", "path": "a.py", "bot": False, "body": "why 2?",
                        "hunk": "@@ -1 +1,11 @@\n start = 0\n+v1 = 1\n+v2 = 2"}]}
    linked = history.link(repo, pr, *landed[7])
    check("history: the ten added lines of the state the reviewer saw", linked["added"] == {"a.py": list(range(2, 12))}, linked)
    check("history: changed in review r, by a fix f, by another commit c, after 60 days not listed",
          linked["fate"] == {"a.py": {3: "r", 6: "f", 9: "c"}}, linked["fate"])
    check("history: the comment sits on its line", [c[0] for c in linked["commented"]["a.py"]] == [3], linked["commented"])
    return json.loads(json.dumps({"repo": "o/r", "language": "Python", "stars": 1, "clone": str(repo), "prs": [linked]}))


def finding(line: int, rule: str = "x", **more) -> dict:
    return {"rule": rule, "sev": "warn", "file": "a.py", "line": line, "msg": "m", "hint": "h", **more}


def scoring(work: Path, linked: dict) -> None:
    folder = work / "linked"
    folder.mkdir()
    (folder / "o__r.json").write_text(json.dumps(linked))
    prs = score.load(folder, "all")
    found = [finding(3), finding(6), finding(4, "y"), finding(8, "y"), finding(1, "file-too-large")]
    t = score.tally(prs, {("o/r", 7): found})
    check("score: two of two on changed lines, none of two on kept ones, a whole-file warning not judged",
          [(t["rules"][r]["acted"], t["rules"][r]["judged"]) for r in ("x", "y", "file-too-large")] == [(2, 2), (0, 2), (0, 0)],
          dict(t["rules"]))
    check("score: chance is the changed share of the file's added lines", abs(t["rules"]["x"]["chance"] - 2 * .2) < 1e-9,
          t["rules"]["x"])
    check("score: recall counts each later fix once", t["repos"]["o/r"][2:4] == [2, 2], t["repos"])
    pr = prs["o/r", 7]
    check("score: a joined warning needs half of its lines changed",
          [score.judged(pr, finding(3, also=a))["acted"] for a in ([4], [4, 5])] == [True, False])
    lo, hi = score.wilson(8, 10)
    check("score: Wilson range of 8 of 10", (round(lo, 2), round(hi, 2)) == (.49, .94), (lo, hi))


def labels(work: Path) -> None:
    old, new, tasks, key = (work / n for n in ("old.jsonl", "new.jsonl", "tasks.jsonl", "key.json"))
    for file, lines in ((old, (3, 4, 5, 6)), (new, (3, 8))):
        file.write_text(json.dumps({"repo": "o/r", "number": 7, "findings": [finding(n) for n in lines]}) + "\n")
    quiet(label.sample, SimpleNamespace(linked=work / "linked", findings=[old, new], part="all", n=9, seed=1, tasks=tasks, key=key))
    rows = [json.loads(x) for x in tasks.read_text().splitlines()]
    check("label: a warning of two versions is read once", len(rows) == 5, rows)
    check("label: the reader sees code and message, no version or repository",
          all(set(r) == {"id", "file", "line", "check", "message", "code"} for r in rows) and "o/r" not in tasks.read_text(), rows[0])
    marks = [work / "a.jsonl", work / "b.jsonl"]
    for i, file in enumerate(marks):
        file.write_text("".join(json.dumps({"id": r["id"], "label": "act" if r["line"] == 3 or (i and r["line"] == 8)
                                            else "pointless", "why": ""}) + "\n" for r in rows))
    args = SimpleNamespace(key=key, labels=marks, json=work / "out.json")
    quiet(label.score, args)
    got = json.loads((work / "out.json").read_text())
    check("label: share worth fixing per version, for both readers and for either",
          [(got[v]["all"][w]["act"], got[v]["all"][w]["read"]) for v in ("old", "new") for w in ("both", "either")]
          == [(1, 4), (1, 4), (1, 2), (2, 2)], got)
    marks[0].write_text("\n".join(marks[0].read_text().splitlines()[1:]) + "\n")
    check("label: a missing label stops the score", quiet(label.score, args)[0] == 1)


def body(work: Path) -> None:
    sealing(work)
    linked = following(work)
    scoring(work, linked)
    labels(work)


if __name__ == "__main__":
    sys.exit(run("checks-eval-", body, lambda: (results[0], results[1])))
