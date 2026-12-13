"""The docs gate: a slice that changes code a doc's Code globs cover in docs/INDEX.md must change the doc or carry a
`Docs-unchanged: <doc>: <reason>` trailer; dead globs, broken links and unreadable rows fail; every doc under the
index's folder is indexed, every indexed doc carries its row's header, and changed docs link to no missing file;
`slice verify` runs it, and `docs uncovered` lists the code no doc covers.
Run: python3 tests/test_docs_check.py"""
import sys
from pathlib import Path

from harness import PLUGIN, run

sys.path.insert(0, str(PLUGIN / "scripts"))
import test_verify_trust as trust
from docs_check import DEFAULT_INDEX, docs_failures, header_exempt, settings
from nonslop_config import ConfigError
from test_verify_trust import CONFIG, check, git, nonslop


def doc(title: str, cell: str, body: str = "") -> str:
    return f"# {title}\n\n> **Covers:** {cell} **Read when:** {cell}\n{body}"


INDEX = """# Index

> **Covers:** i. **Read when:** i.

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/INDEX.md](INDEX.md) | i. | i. | - |
| [docs/a.md](a.md) | a. | a. | `src/*.py`, `src/a.py` |
| [docs/plain.md](plain.md) | p. | p. | - |
| [CHANGELOG.md](../CHANGELOG.md) | c. | c. | - |
| [docs/STATE.md](STATE.md) | s. | s. | - |
"""
FILES = {"src/a.py": "a = 1\n", "src/b.py": "b = 1\n", "src/c.py": "c = 1\n", "lib/d.py": "d = 1\n",
         "docs/a.md": doc("A", "a."), "docs/plain.md": doc("Plain", "p.", "\nSee [the code](../src/a.py).\n"),
         "CHANGELOG.md": "# Changelog\n", "docs/STATE.md": "# State\n", "old.md": "[gone](gone.md)\n",
         ".nonslop.toml": '[state]\nfile = "docs/STATE.md"\n', DEFAULT_INDEX: INDEX}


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
    out = case("withdoc", {"src/a.py": "a = 2\n", "docs/a.md": doc("A", "a.", "\nNew.\n")})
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
    check("an index row without a link cannot be read", out == ["docs: docs/INDEX.md:12 cannot be read"], out)
    unlisted = ["docs: docs/INDEX.md is not in docs/INDEX.md", "docs: docs/STATE.md is not in docs/INDEX.md",
                "docs: docs/a.md is not in docs/INDEX.md", "docs: docs/plain.md is not in docs/INDEX.md"]
    out = case("nocode", {DEFAULT_INDEX: "# Index\n\n| Doc | Covers |\n|---|---|\n| [docs/a.md](a.md) | a |\n"})
    check("an index table without a Code column cannot be read, and leaves its docs unlisted",
          out == ["docs: docs/INDEX.md:3 cannot be read: the table has no Code column", *unlisted], out)
    out = case("noindex", {"src/a.py": "a = 2\n"}, index="docs/NONE.md", default=base)
    check("an index missing at head and on the default branch skips the check", out == [], out)
    out = case("delindex", {DEFAULT_INDEX: None, "src/a.py": "a = 2\n"}, default=base)
    check("deleting the index the default branch has fails instead of switching the check off",
          out == [f"docs: {DEFAULT_INDEX} exists on {base} but not at the slice head"], out)
    out = case("midbody", {"src/a.py": "a = 2\n"}, "Rename a",
               "Docs-unchanged: docs/a.md: refactor, no behaviour change\nand more body text after it", "Signed-off-by: t <t@t>")
    check("a Docs-unchanged line in the body, outside the trailer block, does not excuse the doc",
          out == [missing("docs/a.md", "src/a.py")], out)
    out = case("fragment", {DEFAULT_INDEX: INDEX.replace("(plain.md)", "(plain.md#top)") + "| [q](a.md?x=1) | a. | a. | - |\n",
                            "docs/plain.md": doc("Plain", "p.", "\nMore.\n")})
    check("#fragment and ?query are stripped from index links", out == [], out)
    out = case("linktext", {"src/a.py": "a = 2\n", DEFAULT_INDEX: INDEX.replace("[docs/a.md]", "[the a doc]")},
               "Rename a", "Docs-unchanged: the a doc: refactor with no change")
    check("docs are named and excused by their repo-relative path, not the link text",
          out == [missing("docs/a.md", "src/a.py")], out)
    out = case("noheader", {DEFAULT_INDEX: "# Index\n\n| [docs/a.md](a.md) | a | a | `src/*.py` |\n"})
    check("a table without a header row cannot be read",
          out == ["docs: docs/INDEX.md:3 cannot be read: the table has no Code column", *unlisted], out)

    out = case("unindexed", {"docs/new.md": doc("New", "n.")})
    check("a doc under the index's folder that the index does not list fails",
          out == ["docs: docs/new.md is not in docs/INDEX.md"], out)
    out = case("outside", {"notes/new.md": "# New\n"})
    check("a doc outside the index's folder need not be indexed", out == [], out)
    out = case("nohead", {"docs/a.md": "# A\n\nNo header.\n"})
    check("an indexed doc without the header line after its H1 fails", out == ["docs: docs/a.md header missing"], out)
    out = case("noh1", {"docs/a.md": "> **Covers:** a. **Read when:** a.\n"})
    check("an indexed doc with no H1 has its header missing", out == ["docs: docs/a.md header missing"], out)
    out = case("late", {"docs/a.md": "# A\n\nIntro.\n\n> **Covers:** a. **Read when:** a.\n"})
    check("a header after other text is not the header", out == ["docs: docs/a.md header missing"], out)
    out = case("differs", {"docs/a.md": doc("A", "a.").replace("Read when:** a.", "Read when:** b.")})
    check("a header whose sentence differs from the index row fails",
          out == ["docs: docs/a.md header differs from docs/INDEX.md"], out)
    out = case("selfdiffers", {DEFAULT_INDEX: INDEX.replace("| i. | i. |", "| i. | j. |")})
    check("the index's own header is compared to its own row",
          out == ["docs: docs/INDEX.md header differs from docs/INDEX.md"], out)
    out = case("spaces", {"docs/a.md": "# A\n\n> **Covers:**  a.  **Read when:**   a.  \n"})
    check("surrounding whitespace in a header sentence is ignored", out == [], out)
    out = case("exempt", {".nonslop.toml": '[docs]\nheader_exempt = ["docs/a.md"]\n'})
    check("[docs] header_exempt replaces the default list: without [state], CHANGELOG.md and the old state file need headers",
          out == ["docs: CHANGELOG.md header missing", "docs: docs/STATE.md header missing"], out)
    out = case("exempted", {".nonslop.toml": '[state]\nfile = "docs/STATE.md"\n[docs]\nheader_exempt = ["docs/a.md"]\n',
                            "docs/a.md": "# A\n"})
    check("a doc [docs] header_exempt names needs no header, and the default list no longer applies",
          out == ["docs: CHANGELOG.md header missing"], out)
    out = case("badexempt", {".nonslop.toml": '[docs]\nheader_exempt = "docs/a.md"\n'})
    check("a [docs] header_exempt that is not a list is a config error",
          out == [".nonslop.toml: [docs].header_exempt must be a list of path globs, got 'docs/a.md'"], out)
    out = case("shipped", {DEFAULT_INDEX: INDEX + "| [plugin/x.md](../plugin/x.md) | x. | x. | - |\n", "plugin/x.md": "# X\n"})
    check("a doc under plugin/ keeps its own format", out == [], out)

    out = case("brokendoclink", {"docs/a.md": doc("A", "a.", "\nSee [b](b.md#top) and [ok](plain.md) and [up](../src/).\n")})
    check("a changed doc linking to a missing file fails, naming the line",
          out == ["docs: docs/a.md:5 links to b.md#top, which does not exist"], out)
    out = case("goodlinks", {"docs/a.md": doc("A", "a.", "\n[web](https://x.y/z) [mail](mailto:a@b.c) [top](#top) "
                                                        "[root](/src/a.py) [q](plain.md?x=1)\n"
                                                        "```md\n[fenced](nowhere.md)\n```\n`[code](nowhere.md)`\n")})
    check("web, mail, anchor, root-relative and existing links pass, and links in code are not links", out == [], out)
    out = case("unchangedlink", {"src/a.py": "a = 2\n", "docs/a.md": doc("A", "a.", "\nNew.\n")})
    check("a broken link in a doc the slice did not change is not judged", out == [], out)

    check("the check is on with docs/INDEX.md by default", settings({}) == (True, DEFAULT_INDEX))
    check("[docs] check = false turns it off", settings({"docs": {"check": False}})[0] is False)
    check("[docs] index names another index", settings({"docs": {"index": "x/I.md"}}) == (True, "x/I.md"))
    check("[docs] header_exempt defaults to CHANGELOG.md and THIRD_PARTY.md",
          header_exempt({}) == ["CHANGELOG.md", "THIRD_PARTY.md"])
    check("[docs] header_exempt overrides the default list", header_exempt({"header_exempt": ["x/*.md"]}) == ["x/*.md"])
    for bad in ({"docs": {"check": "no"}}, {"docs": {"index": 3}}, {"docs": 1}, {"docs": {"header_exempt": "x.md"}},
                {"docs": {"header_exempt": [1]}}, {"docs": {"uncovered_ignore": "x"}}):
        try:
            settings(bad)
            check(f"{bad} is a config error", False)
        except ConfigError as error:
            check(f"{bad} is a config error", "[docs]" in str(error), error)


def wired(work: Path, name: str, config: str) -> Path:
    repo = trust.make_repo(work, name, config)
    (repo / "docs").mkdir()
    (repo / "docs" / "app.md").write_text(doc("App", "app."), encoding="utf-8")
    (repo / DEFAULT_INDEX).write_text("# Index\n\n> **Covers:** i. **Read when:** i.\n\n"
                                      "| Doc | Covers | Read when | Code |\n|---|---|---|---|\n"
                                      "| [docs/INDEX.md](INDEX.md) | i. | i. | - |\n"
                                      "| [docs/app.md](app.md) | app. | app. | `src/*.py` |\n", encoding="utf-8")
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
                 lambda tree: (change_app(tree), (tree / "docs" / "app.md").write_text(doc("App", "app.", "\nTwo.\n"), encoding="utf-8")))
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


def uncovered(work: Path) -> None:
    repo = work / "uncovered"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    files = {"src/a.py": "", "lib/d.py": "", "lib/e.py": "", "top.cfg": "", "eval/x.py": "", "ignored/x.txt": "",
             "README.md": "", "docs/a.md": "", ".nonslop.toml": '[docs]\nuncovered_ignore = ["ignored/**"]\n',
             DEFAULT_INDEX: "| Doc | Code |\n|---|---|\n| [docs/a.md](a.md) | `src/*.py` |\n"}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", *files)
    git(repo, "commit", "-qm", "base")
    result = nonslop(repo, "docs", "uncovered")
    check("docs uncovered groups the uncovered code by top-level folder and exits 0; docs, eval/ and ignored globs are left out",
          result.returncode == 0 and result.stdout == f"4 files no Code glob in {DEFAULT_INDEX} matches:\n"
          "./ (2)\n  .nonslop.toml\n  top.cfg\nlib/ (2)\n  lib/d.py\n  lib/e.py\n", result.stdout + result.stderr)
    (repo / DEFAULT_INDEX).write_text("| Doc | Code |\n|---|---|\n| [docs/a.md](a.md) | `**` |\n", encoding="utf-8")
    git(repo, "commit", "-qam", "cover all")
    result = nonslop(repo, "docs", "uncovered")
    check("docs uncovered says so when every file is covered",
          result.returncode == 0 and result.stdout == "all code is covered\n", result.stdout + result.stderr)
    git(repo, "rm", "-q", DEFAULT_INDEX)
    git(repo, "commit", "-qm", "no index")
    result = nonslop(repo, "docs", "uncovered")
    check("docs uncovered exits 2 with no index", result.returncode == 2 and "no docs/INDEX.md at HEAD" in result.stderr,
          result.stdout + result.stderr)
    result = nonslop(repo, "docs", "covered")
    check("docs with another subcommand is a usage error", result.returncode == 2 and "usage:" in result.stderr, result.stderr)


def body(work: Path) -> None:
    unit(work)
    verify(work)
    uncovered(work)


if __name__ == "__main__":
    sys.exit(run("test-docs-check-", body, lambda: (trust.passed, trust.failed)))
