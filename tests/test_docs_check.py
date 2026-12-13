"""The docs gate: a slice that changes code a doc's Code globs cover in docs/INDEX.md must change the doc or carry a
`Docs-unchanged: <doc>: <reason>` trailer; dead globs, broken links and unreadable rows fail; `slice verify` runs it.
Run: python3 tests/test_docs_check.py"""
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import test_verify_trust as trust
from docs_check import DEFAULT_INDEX, docs_failures, settings
from nonslop_config import ConfigError
from test_verify_trust import CONFIG, check, git, nonslop

INDEX = """# Index

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/a.md](a.md) | a | a | `src/*.py`, `src/a.py` |
| [docs/plain.md](plain.md) | p | p | - |
"""
FILES = {"src/a.py": "a = 1\n", "src/b.py": "b = 1\n", "src/c.py": "c = 1\n", "lib/d.py": "d = 1\n",
         "docs/a.md": "# A\n", "docs/plain.md": "# Plain\n", DEFAULT_INDEX: INDEX}


def missing(doc: str, files: str) -> str:
    return f"docs: {files} is covered by {doc}: update {doc}, or add a commit trailer `Docs-unchanged: {doc}: <reason>`"


def unit(work: Path) -> None:
    repo = work / "unit"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for path, text in FILES.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", *FILES)
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")

    def case(name: str, files: dict, *message: str, index: str = DEFAULT_INDEX, default: str | None = None) -> list[str]:
        git(repo, "checkout", "-q", "-b", name, base)
        for path, text in files.items():
            if text is None:
                git(repo, "rm", "-q", path)
                continue
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text, encoding="utf-8")
            git(repo, "add", path)
        git(repo, "commit", "-q", *[arg for text in message or (name,) for arg in ("-m", text)])
        return docs_failures(repo, base, git(repo, "rev-parse", "HEAD"), index, default)

    out = case("nodoc", {"src/a.py": "a = 2\n"})
    check("covered code changed with no doc change and no trailer fails once, naming file and doc",
          out == [missing("docs/a.md", "src/a.py")], out)
    out = case("withdoc", {"src/a.py": "a = 2\n", "docs/a.md": "# A\n\nNew.\n"})
    check("covered code changed together with its doc passes", out == [], out)
    out = case("trailer", {"src/a.py": "a = 2\n"}, "Rename a", "Docs-unchanged: docs/a.md: refactor, no behaviour change")
    check("a Docs-unchanged trailer with a reason of three words or more passes", out == [], out)
    out = case("lower", {"src/a.py": "a = 2\n"}, "Rename a", "docs-unchanged: docs/a.md: tests only, nothing else")
    check("the trailer key matches in any case", out == [], out)
    out = case("short", {"src/a.py": "a = 2\n"}, "Rename a", "Docs-unchanged: docs/a.md: just refactor")
    check("a trailer with a two-word reason fails", out == [missing("docs/a.md", "src/a.py")], out)
    out = case("otherpath", {"src/a.py": "a = 2\n"}, "Rename a", "Docs-unchanged: a.md: refactor with no change")
    check("a trailer naming the doc by another path than the index's fails", out == [missing("docs/a.md", "src/a.py")], out)
    out = case("many", {"src/a.py": "a = 2\n", "src/b.py": None, "src/c.py": "c = 2\n", "src/e.py": "e = 1\n"})
    check("one failure per doc names three files and counts the rest, deleted files included",
          out == [missing("docs/a.md", "src/a.py, src/b.py, src/c.py and 1 more")], out)
    out = case("uncovered", {"lib/d.py": "d = 2\n"})
    check("code no doc covers passes", out == [], out)
    out = case("deadglob", {DEFAULT_INDEX: INDEX.replace("`src/a.py` |", "`src/a.py`, `gone/**` |")})
    check("a Code glob that matches no tracked file fails", out == ["docs: docs/a.md Code glob gone/** matches no file"], out)
    out = case("brokenlink", {DEFAULT_INDEX: INDEX + "| [docs/gone.md](gone.md) | g | g | - |\n"})
    check("an index row linking to a missing file fails", out == ["docs: docs/INDEX.md links to docs/gone.md, which does not exist"], out)
    out = case("badrow", {DEFAULT_INDEX: INDEX + "| docs/plain.md | p | p | - |\n"})
    check("an index row without a link cannot be read", out == ["docs: docs/INDEX.md:7 cannot be read"], out)
    out = case("nocode", {DEFAULT_INDEX: "# Index\n\n| Doc | Covers |\n|---|---|\n| [docs/a.md](a.md) | a |\n"})
    check("an index table without a Code column cannot be read",
          out == ["docs: docs/INDEX.md:3 cannot be read: the table has no Code column"], out)
    out = case("noindex", {"src/a.py": "a = 2\n"}, index="docs/NONE.md", default=base)
    check("an index missing at head and on the default branch skips the check", out == [], out)
    out = case("delindex", {DEFAULT_INDEX: None, "src/a.py": "a = 2\n"}, default=base)
    check("deleting the index the default branch has fails instead of switching the check off",
          out == [f"docs: {DEFAULT_INDEX} exists on {base} but not at the slice head"], out)
    out = case("midbody", {"src/a.py": "a = 2\n"}, "Rename a",
               "Docs-unchanged: docs/a.md: refactor, no behaviour change\nand more body text after it", "Signed-off-by: t <t@t>")
    check("a Docs-unchanged line in the body, outside the trailer block, does not excuse the doc",
          out == [missing("docs/a.md", "src/a.py")], out)
    out = case("fragment", {DEFAULT_INDEX: INDEX.replace("(plain.md)", "(plain.md#top)") + "| [q](a.md?x=1) | q | q | - |\n",
                            "docs/plain.md": "# Plain\n\nMore.\n"})
    check("#fragment and ?query are stripped from index links", out == [], out)
    out = case("linktext", {"src/a.py": "a = 2\n", DEFAULT_INDEX: INDEX.replace("[docs/a.md]", "[the a doc]")},
               "Rename a", "Docs-unchanged: the a doc: refactor with no change")
    check("docs are named and excused by their repo-relative path, not the link text",
          out == [missing("docs/a.md", "src/a.py")], out)
    out = case("noheader", {DEFAULT_INDEX: "# Index\n\n| [docs/a.md](a.md) | a | a | `src/*.py` |\n"})
    check("a table without a header row cannot be read",
          out == ["docs: docs/INDEX.md:3 cannot be read: the table has no Code column"], out)

    check("the check is on with docs/INDEX.md by default", settings({}) == (True, DEFAULT_INDEX))
    check("[docs] check = false turns it off", settings({"docs": {"check": False}})[0] is False)
    check("[docs] index names another index", settings({"docs": {"index": "x/I.md"}}) == (True, "x/I.md"))
    for bad in ({"docs": {"check": "no"}}, {"docs": {"index": 3}}, {"docs": 1}):
        try:
            settings(bad)
            check(f"{bad} is a config error", False)
        except ConfigError as error:
            check(f"{bad} is a config error", "[docs]" in str(error), error)


def wired(work: Path, name: str, config: str) -> Path:
    repo = trust.make_repo(work, name, config)
    (repo / "docs").mkdir()
    (repo / "docs" / "app.md").write_text("# App\n", encoding="utf-8")
    (repo / DEFAULT_INDEX).write_text("| Doc | Code |\n|---|---|\n| [docs/app.md](app.md) | `src/*.py` |\n",
                                      encoding="utf-8")
    git(repo, "add", "docs/app.md", DEFAULT_INDEX)
    git(repo, "commit", "-qm", "index")
    git(repo, "push", "-q", "origin", "main")
    return repo


def change_app(tree: Path) -> None:
    (tree / "src" / "app.py").write_text("def app():\n    return 2\n", encoding="utf-8")


def verify(work: Path) -> None:
    repo = wired(work, "on", CONFIG)
    trust.branch(repo, "nodoc", "src/", change_app)
    result = nonslop(repo, "slice", "verify", "claude/nodoc")
    check("slice verify fails a slice that changes covered code without its doc",
          result.returncode == 1 and f"FAIL {missing('docs/app.md', 'src/app.py')}" in result.stdout,
          result.stdout + result.stderr)
    trust.branch(repo, "withdoc", "src/, docs/app.md",
                 lambda tree: (change_app(tree), (tree / "docs" / "app.md").write_text("# App\n\nTwo.\n", encoding="utf-8")))
    result = nonslop(repo, "slice", "verify", "claude/withdoc")
    check("slice verify passes the same change with its doc updated",
          result.returncode == 0 and "docs:" not in result.stdout, result.stdout + result.stderr)

    trust.branch(repo, "delindex", "src/, docs/", lambda tree: (change_app(tree), (tree / DEFAULT_INDEX).unlink()))
    result = nonslop(repo, "slice", "verify", "claude/delindex")
    check("slice verify fails a slice that deletes the index the default branch has",
          result.returncode == 1 and f"FAIL docs: {DEFAULT_INDEX} exists on origin/main but not at the slice head" in result.stdout,
          result.stdout + result.stderr)

    repo = wired(work, "off", CONFIG + "[docs]\ncheck = false\n")
    trust.branch(repo, "nodoc", "src/", change_app)
    result = nonslop(repo, "slice", "verify", "claude/nodoc")
    check("[docs] check = false skips the docs gate in slice verify",
          result.returncode == 0 and "docs:" not in result.stdout, result.stdout + result.stderr)

    repo = wired(work, "bad", CONFIG + "[docs]\ncheck = 'no'\n")
    trust.branch(repo, "nodoc", "src/", change_app)
    result = nonslop(repo, "slice", "verify", "claude/nodoc")
    check("a [docs] check that is not a boolean fails verify as a config error",
          result.returncode == 1 and "FAIL .nonslop.toml: [docs].check must be true or false" in result.stdout,
          result.stdout + result.stderr)


def body(work: Path) -> None:
    unit(work)
    verify(work)


if __name__ == "__main__":
    sys.exit(run("test-docs-check-", body, lambda: (trust.passed, trust.failed)))
