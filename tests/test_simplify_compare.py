"""Comparing two versions without a model: files, revisions, folders, scripts, reports and exit codes.
Run: python3 tests/test_simplify_compare.py"""
import contextlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path

from harness import PLUGIN, run
from simplify_command import Checks, tool

TOOL = PLUGIN / "tools" / "simplify"
simplify_compare = importlib.import_module("simplify_compare")

check = Checks()
OLD = '''"""Prices."""


def total(prices: list[int], percent: int = 0) -> int:
    """What all of them cost, some percent off."""
    result = 0
    for price in prices:
        if price < 0:
            raise ValueError(f"negative price {price}")
        result = result + price
    if percent > 50:
        percent = 50
    return result - result * percent // 100
'''
GOOD = '''"""Prices."""


def total(prices: list[int], percent: int = 0) -> int:
    for price in prices:
        if price < 0:
            raise ValueError(f"negative price {price}")
    full = sum(prices)
    return full - full * min(percent, 50) // 100
'''
BAD = GOOD.replace("min(percent, 50)", "min(percent, 49)")
NEEDS_PACKAGE = OLD.replace("def total", "import rounding\n\n\ndef total").replace(
    "return result -", "return rounding.off(result) -")
PACKAGE = "def off(number: int) -> int:\n    return number\n"
JS_OLD = """export function initials(name) {
  const out = [];
  for (const word of name.split(" ")) {
    if (word.length > 0) {
      out.push(word[0].toUpperCase());
    }
  }
  return out.join("");
}
"""
JS_GOOD = """export function initials(name) {
  return name.split(" ").filter((word) => word).map((word) => word[0].toUpperCase()).join("");
}
"""


def compared(folder: Path, *argv: str) -> tuple[int, dict]:
    code, out, err = tool(folder, "--check-only", *argv, "--no-sandbox", "--json")
    return code, json.loads(out) if out else {"results": [], "said": err}


def write(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def git(folder: Path, *command: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *command], cwd=folder, check=True,
                   capture_output=True)


def relative_folders(work: Path) -> None:
    """In a sandbox the engine only knows folders relative to where it was started, and its workers move elsewhere."""
    area = write(work / "relative", {
        "old/shop/prices.py": NEEDS_PACKAGE, "new/shop/prices.py": NEEDS_PACKAGE.replace("> 50", "> 51"),
        "same/shop/prices.py": NEEDS_PACKAGE.replace("result = result + price", "result += price"),
        "packages/rounding.py": PACKAGE})
    shutil.copytree(TOOL / "oldnew", area / "engine" / "oldnew", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(TOOL / "oldnew_engine.py", area / "engine" / "oldnew_engine.py")
    for new, verdict in (("new", "different"), ("same", "no difference found")):
        where = {"module": "prices", "path": "prices.py"}
        (area / "job.json").write_text(json.dumps({"old": {"root": "old/shop", **where}, "new": {
            "root": f"{new}/shop", **where}, "seconds": 8}), encoding="utf-8")
        done = subprocess.run([sys.executable, "engine/oldnew_engine.py", "job.json", "result.json"], cwd=area, text=True,
                              env={**os.environ, "PYTHONPATH": "packages"}, capture_output=True, check=False)
        result = json.loads((area / "result.json").read_text(encoding="utf-8")) if not done.returncode else {}
        check(f"folders relative to the start: {verdict}", result.get("verdict") == verdict,
              done.stderr[-800:] or [result.get("verdict"), result.get("reason"), result.get("differences")])


@contextlib.contextmanager
def fake_sandbox(*, works: bool, late: int | None = None) -> Iterator[list[dict]]:
    """Stands in for the sandbox piece, whose agreed interface this follows."""
    calls: list[dict] = []
    module = types.ModuleType("sandbox")

    class SandboxUnavailable(Exception):
        pass

    def start(cmd: list[str], workdir: Path, *, image: str | None = None, timeout: float = 300, network: bool = False,
              env: dict[str, str] | None = None) -> types.SimpleNamespace:
        calls.append({"cmd": cmd, "network": network, "image": image, "env": env})
        if not works:
            raise SandboxUnavailable("nothing here can hold a program in")
        done = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False,
                              env={"PATH": os.environ["PATH"], **(env or {})})
        return types.SimpleNamespace(code=done.returncode if late is None else late, out=done.stdout, err=done.stderr,
                                     seconds=1.0, timed_out=late is not None, backend="fake")

    vars(module).update(run=start, SandboxUnavailable=SandboxUnavailable)
    sys.modules["sandbox"] = module
    try:
        yield calls
    finally:
        del sys.modules["sandbox"]


def replayed(work: Path, finding: dict, name: str, versions: tuple[str, str]) -> list[str]:
    """What the finding's own script prints with each version in place of the old file."""
    answers = []
    for number, version in enumerate(versions):
        place = write(work / f"replay-{name}-{number}", {**finding["proof"]["files"], name: version})
        done = subprocess.run(finding["proof"]["command"], cwd=place, capture_output=True, text=True, check=False)
        answers.append(done.stdout + done.stderr)
    return answers


def files(work: Path) -> None:
    here = write(work / "files", {"old.py": OLD, "good.py": GOOD, "bad.py": BAD, "same.py": "# a note\n" + OLD,
                                  "broken.py": "def total(:\n", "notes.txt": "x"})
    code, data = compared(here, "old.py", "good.py", "--seconds", "10")
    result = data["results"][0]
    check("a correct rewrite: exit 0, no difference found", (code, result["verdict"]) == (0, "no difference found"),
          [code, result])
    check("the result says how many inputs and planted faults", result["inputs"] > 100 and result["strength"]["share"] >= 0.8,
          [result["inputs"], result.get("strength")])
    check("a run without a sandbox is noted", any("without a sandbox" in note for note in data["notes"]), data["notes"])

    code, data = compared(here, "old.py", "bad.py", "--seconds", "10", "--report", "out/result.html")
    result = data["results"][0]
    check("a wrong rewrite: exit 1, different", (code, result["verdict"]) == (1, "different"), [code, result])
    finding = data["findings"][0]
    check("the finding has the agreed fields", finding.keys() >= {"id", "title", "severity", "file", "line", "why", "proof"}
          and finding["proof"].keys() == {"files", "command", "output_head", "output_base", "status"}, finding)
    answers = replayed(work, finding, "old.py", (OLD, BAD))
    check("the script in the finding shows the difference by itself", answers[0] != answers[1], answers)
    page = (here / "out" / "result.html").read_text(encoding="utf-8")
    check("the HTML report shows the input and both results", "<!doctype html>" in page and "total(" in page
          and "Which one looks wrong" in page and "Not covered" in page, page[-1500:])

    code, out, _ = tool(here, "--check-only", "old.py", "good.py", "--no-sandbox", "--seconds", "8", "--report", "r.md")
    page = (here / "r.md").read_text(encoding="utf-8")
    check("no difference never reads as proof", all("evidence, not proof" in text for text in (out, page))
          and "Not covered" in page, out)
    code, data = compared(here, "old.py", "same.py")
    check("only a comment differs: said as such", data["results"][0]["verdict"] == "refused"
          and "same code" in data["results"][0]["reason"], data)
    code, data = compared(here, "old.py", "broken.py")
    check("broken syntax is refused with a reason", code == 1 and "not valid Python" in data["results"][0]["reason"], data)
    for argv, why in ((("old.py", "notes.txt"), "--run"), (("old.py", "nothere.py"), "no git revision")):
        code, out, err = tool(here, "--check-only", *argv, "--no-sandbox")
        check(f"usage error for {argv[1]}", code == 2 and why in err, [code, err])


def edges_and_queues(work: Path) -> None:
    """Faults that random inputs almost never show: one exact distance, and the order of use in a full cache."""
    span = ("def span(low: int, high: int) -> str:\n    if high - low > 73519:\n        return 'long'\n"
            "    return 'short'\n")
    cache = ("class Cache:\n    def __init__(self, size: int) -> None:\n        self._size = max(size, 1)\n"
             "        self._kept: dict[str, int] = {}\n\n    def read(self, key: str) -> int | None:\n"
             "        if key not in self._kept:\n            return None\n        found = self._kept.pop(key)\n"
             "        self._kept[key] = found\n        return found\n\n    def write(self, key: str, number: int) -> None:\n"
             "        self._kept.pop(key, None)\n        self._kept[key] = number\n"
             "        if len(self._kept) > self._size:\n            del self._kept[next(iter(self._kept))]\n")
    write(work, {"span.py": span, "span2.py": span.replace(" > 73519", " >= 73519"), "cache.py": cache,
                 "cache2.py": cache.replace("        found = self._kept.pop(key)\n        self._kept[key] = found\n"
                                            "        return found\n", "        return self._kept[key]\n")})
    for name, why in (("span", "one exact distance"), ("cache", "which entry a full cache drops")):
        code, data = compared(work, f"{name}.py", f"{name}2.py", "--seconds", "30")
        check(f"found: {why}", (code, data["results"][0]["verdict"]) == (1, "different"), data["results"][0])


def no_false_alarms(work: Path) -> None:
    """Correct rewrites that differ only on inputs the code is not made for, and code that needs a useful file."""
    sizes = ("def sizes(rows: list[list[str]]) -> list[int]:\n    found = []\n    for row in rows:\n"
             "        for place, cell in enumerate(row):\n            if place >= len(found):\n"
             "                found.append(0)\n            found[place] = max(found[place], len(cell))\n    return found\n")
    short = ("from itertools import zip_longest\n\n\ndef sizes(rows: list[list[str]]) -> list[int]:\n"
             "    return [max(map(len, column)) for column in zip_longest(*rows, fillvalue='')]\n")
    names = ("import json\n\n\ndef names(path: str) -> list[str]:\n    with open(path) as file:\n"
             "        data = json.load(file)\n    found = []\n    for row in data['rows']:\n"
             "        if row['name'] != '':\n            found.append(row['name'])\n    return found\n")
    fewer = ("import json\n\n\ndef names(path: str) -> list[str]:\n    with open(path) as file:\n"
             "        return [row['name'] for row in json.load(file)['rows'] if row['name'] != '']\n")
    rows = ("def owners(rows):\n    found = []\n    for row in rows:\n        if row['owner'] not in found:\n"
            "            found.append(row['owner'])\n    found.sort()\n    return found\n")
    label = "def label(marks: set[float]) -> str:\n    text = f'{marks}'\n    if text == '{0.0}':\n        return 'zero'\n" \
            "    return 'marks ' + text\n"
    write(work, {"label.py": label, "label2.py": "def label(marks: set[float]) -> str:\n"
                 "    text = str(marks)\n    return 'zero' if text == '{0.0}' else f'marks {text}'\n",
                 "sizes.py": sizes, "sizes2.py": short, "names.py": names, "names2.py": fewer, "rows.py": rows,
                 "rows2.py": "def owners(rows):\n    return sorted({row['owner'] for row in rows})\n",
                 "rows3.py": "def owners(rows):\n    return sorted({row['owner'] for row in rows if row['owner']})\n",
                 "names3.py": fewer.replace(" if row['name'] != ''", " if row['name'].strip()")})
    for old, new, wanted, why in (
            ("sizes.py", "sizes2.py", "no difference found", "lists nested deeper than the annotation says do not count"),
            ("names.py", "names2.py", "no difference found", "code that reads JSON gets files it can use"),
            ("label.py", "label2.py", "no difference found", "the order of a set that holds a NaN is no answer"),
            ("rows.py", "rows2.py", "no difference found", "a list in a field that nothing asks a list for does not count"),
            ("rows.py", "rows3.py", "different", "a field left out when it is empty"),
            ("names.py", "names3.py", "different", "a mistake that shows only with a fitting JSON file")):
        _, data = compared(work, old, new, "--seconds", "20")
        check(why, data["results"][0]["verdict"] == wanted, data["results"][0])


def refusals(work: Path) -> None:
    here = write(work / "refusals", {
        "old.py": "import time\n\n\ndef pick(items: list[int]) -> list:\n"
                  "    return [len(items), round(time.clock_gettime(time.CLOCK_MONOTONIC), 2)]\n",
        "new.py": "import time\n\n\ndef pick(items: list[int]) -> list:\n    size = len(items)\n"
                  "    return [size, round(time.clock_gettime(time.CLOCK_MONOTONIC), 2)]\n",
        "deaf.py": "def note(text: str) -> None:\n    size = len(text) + 1\n    size = size * 2\n    if size > 5:\n"
                   "        size = 7\n",
        "deaf2.py": "def note(text: str) -> None:\n    size = 2 * (1 + len(text))\n    if size > 5:\n        size = 7\n"})
    code, data = compared(here, "deaf.py", "deaf2.py", "--seconds", "6")
    result = data["results"][0]
    check("code whose faults nobody can see is refused", (code, result["verdict"]) == (1, "refused")
          and "planted" in result["reason"], result)
    code, data = compared(here, "old.py", "new.py", "--seconds", "6")
    check("answers that change from run to run never pass", data["results"][0]["verdict"] == "refused", data["results"][0])
    (here / "latin.py").write_bytes("NAME = 'caf\u00e9'\n".encode("latin-1"))
    code, data = compared(here, "latin.py", "old.py", "--seconds", "6")
    check("a file that is not UTF-8 is refused", (code, data["results"][0]["verdict"]) == (1, "refused"), data)


def unfinished(work: Path) -> None:
    """A comparison that did not get to its end may not look like a clean one."""
    here = write(work / "unfinished", {"old.py": OLD, "new.py": GOOD, "one/a.py": OLD, "one/b.py": GOOD, "two/a.py": OLD,
                                       "one/notes.txt": "1", "two/notes.txt": "2"})
    for code_given in (0, 9):
        with fake_sandbox(works=True, late=code_given):
            code, out, _ = tool(here, "--check-only", "old.py", "new.py", "--seconds", "4", "--json")
        result = json.loads(out)["results"][0]
        check(f"a comparison that ran out of time with code {code_given} is refused", (code, result["verdict"]) == (1, "refused")
              and "itself stopped" in result["reason"], result)
    git(here, "init", "-q")
    write(here, {".gitignore": "one/\ntwo/\n"})
    code, data = compared(here, "one", "two")
    check("a source file that is gone is no clean result", code == 1 and [(each["path"], each["verdict"]) for each in data[
        "results"]] == [("b.py", "refused")], [code, data])
    check("other files that differ are named", any("notes.txt" in note for note in data["notes"]), data["notes"])


def few_script_faults(work: Path) -> None:
    slow = "const spent = (() => { let n = 0; for (let i = 0; i < 1e9; i++) n += i % 7; return n })();\n"
    sums = "\n".join(f"  if (n > {i} && n < {i + 5}) sum += n * {i + 2}" for i in range(12))
    text = f"{slow}export function weigh(n) {{\n  let sum = 0\n{sums}\n  return sum\n}}\n"
    here = write(work / "few", {"old.mjs": text, "new.mjs": text.replace("let sum = 0", "let sum = 1 - 1")})
    code, data = compared(here, "old.mjs", "new.mjs", "--seconds", "3")
    result = data["results"][0]
    check("a strength measured on a handful of faults does not count", (code, result["verdict"]) == (1, "refused")
          and "time was too short" in result["reason"], result)


def trees(work: Path) -> None:
    here = write(work / "tree", {"shop/__init__.py": "", "shop/prices.py": OLD, "shop/other.py": "LIMIT = 3\n",
                                 ".gitignore": "scratch/\n"})
    git(here, "init", "-q")
    git(here, "add", "shop", ".gitignore")
    git(here, "commit", "-qm", "one")
    write(here, {"shop/prices.py": BAD, "shop/extra.py": "X = 1\n", "scratch/a.py": OLD, "scratch/b.py": GOOD})
    git(here, "add", "shop")
    git(here, "commit", "-qm", "two")
    code, data = compared(here, "HEAD~1", "HEAD", "--seconds", "8")
    check("two revisions: the changed file alone is compared", code == 1
          and [each["path"] for each in data["results"]] == ["shop/prices.py"], [code, data])
    check("a new file is named as not compared", any("shop/extra.py" in note for note in data["notes"]), data["notes"])
    code, data = compared(here, "HEAD~1:shop/prices.py", "shop/prices.py", "--seconds", "8")
    check("a revision against the working file", code == 1 and data["results"][0]["verdict"] == "different", [code, data])
    code, data = compared(here, "HEAD", "HEAD")
    check("the same revision twice: nothing to compare, exit 0", (code, data["results"]) == (0, []), [code, data])
    code, data = compared(here, "scratch/a.py", "scratch/b.py", "--seconds", "8")
    check("files that git ignores work", (code, data["results"][0]["verdict"]) == (0, "no difference found"), data)
    roots = [(str(root), module) for root, module in simplify_compare.import_roots(here, "shop/prices.py")]
    check("a module in a package is imported by its full name", roots[0] == (".", "shop.prices"), roots)


def sandboxed(work: Path) -> None:
    here = write(work / "boxed", {"old.py": OLD, "good.py": GOOD})
    with fake_sandbox(works=True) as calls:
        code, out, err = tool(here, "--check-only", "old.py", "good.py", "--seconds", "8", "--json")
    check("through the sandbox interface, without network", code == 0 and len(calls) == 1 and calls[0]["network"] is False,
          [code, err, calls])
    with fake_sandbox(works=False):
        code, out, err = tool(here, "--check-only", "old.py", "good.py", "--seconds", "8")
    check("no sandbox: stops and says how to go on", code == 2 and "--no-sandbox" in err and not out, [code, out, err])


def environments(work: Path) -> None:
    """A project whose code needs an installed package finds the one in its virtual environment."""
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    here = write(work / "installed", {
        "old.py": NEEDS_PACKAGE, "new.py": NEEDS_PACKAGE.replace("result = result + price", "result += price"),
        ".venv/pyvenv.cfg": f"home = {Path(sys.executable).resolve().parent}\nversion = {version}\n",
        f".venv/lib/python{version}/site-packages/rounding.py": PACKAGE})
    for name, argv in (("linked", ["--no-sandbox"]), ("copied into a sandbox", [])):
        with fake_sandbox(works=True):
            code, out, err = tool(here, "--check-only", "old.py", "new.py", "--seconds", "8", "--json", *argv)
        check(f"packages of a virtual environment, {name}", code == 0, json.loads(out)["results"][0] if out else err)


def scripts(work: Path) -> None:
    if not shutil.which("node"):
        print("skip JavaScript: no node here")
        return
    bad = JS_GOOD.replace("(word) => word)", "(word) => word.length > 1)")
    here = write(work / "scripts", {"old.mjs": JS_OLD, "good.mjs": JS_GOOD, "bad.mjs": bad})
    code, data = compared(here, "old.mjs", "good.mjs", "--seconds", "8", "--report", "js.md")
    check("JavaScript, correct", (code, data["results"][0]["verdict"]) == (0, "no difference found"), data)
    page = (here / "js.md").read_text(encoding="utf-8")
    check("a JavaScript report does not claim that calls are stopped", "only the sandbox stops" in page
          and "are stopped" not in page, page)
    own = """export function unique(items) {
  const seen = new Set();
  for (const item of items) {
    if (item === 0) throw new RangeError("no zero");
    seen.add(item);
  }
  return [...seen];
}
"""
    short = """export function unique(items) {
  if (items?.includes(0)) throw new RangeError("no zero");
  return [...new Set(items)];
}
"""
    write(here, {"own.mjs": own, "short.mjs": short, "other.mjs": short.replace("RangeError", "TypeError")})
    result = compared(here, "own.mjs", "short.mjs", "--seconds", "8")[1]["results"][0]
    check("a call without its argument does not count, though the file has a RangeError of its own",
          (result["verdict"], len(result["on_unusual_inputs"]) > 0) == ("no difference found", True), result)
    result = compared(here, "own.mjs", "other.mjs", "--seconds", "8")[1]["results"][0]
    check("another kind of error, raised by the code itself, counts", result["verdict"] == "different", result)
    code, data = compared(here, "old.mjs", "bad.mjs", "--seconds", "8")
    check("JavaScript, wrong", (code, data["results"][0]["verdict"]) == (1, "different"), data)
    answers = replayed(work, data["findings"][0], "old.mjs", (JS_OLD, bad))
    check("the JavaScript finding can be run by itself", answers[0] != answers[1], answers)


def body(work: Path) -> None:
    for part in (relative_folders, files, edges_and_queues, no_false_alarms, refusals, unfinished,
                 few_script_faults, trees, sandboxed, environments, scripts):
        part(work)


if __name__ == "__main__":
    sys.exit(run("simplify-compare", body, check.counts))
