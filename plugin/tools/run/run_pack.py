"""The context pack: what a worker needs to know about the repository, found by search and not by a model.

Files are ranked by how many of the request's rarer words their paths and texts hold. The pack names each one
with the lines its functions and classes stand on, so a worker opens the right part of the right file first.
"""

import ast
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

from guard import is_secret
from nonslop_config import git_out

# A .txt is as often read by a program (requirements.txt, CMakeLists.txt, word lists) as by a person.
TEXTS = re.compile(r"(^|/)([^/]+\.(md|rst)|(readme|changelog|changes|license|licence|copying|notice|authors|contributors|news"
                   r"|history|todo)\.txt)$", re.IGNORECASE)
CONVENTION_FILES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", ".github/CONTRIBUTING.md")
MAX_FILE_BYTES = 400_000
MAX_TERMS = 24
STOP = set("""a about add all also an and any are as at be been but by can change check code do does done each else
error file files fix for from function get give has have if in into is it its line make may more must need new no
not of on one only or other out run same set should so some support test tests than that the their them then there
these they this to true false use used user using value want was we when where which will with without work you
your""".split())
SKIPPED_DIRS = {"node_modules", "vendor", "dist", "build", "target", ".venv", "venv", "generated", "__pycache__"}
SKIPPED_NAMES = re.compile(r"(\.min\.(js|css)|\.lock|-lock\.(json|yaml)|\.(png|jpe?g|gif|ico|svg|pdf|zip|gz|woff2?|ttf|"
                           r"mp[34]|wasm|so|dll|jar|bin|snap|map|csv))$", re.IGNORECASE)
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)(test_[^/]*|[^/]*(_test|\.test|\.spec|_spec|Test|Tests|IT))"
                       r"\.\w+$")
# One line that opens a definition, in the languages a parser is not at hand for.
DEFINITION = re.compile(
    r"^\s*(?:(?:export|default|public|private|protected|internal|static|final|abstract|async|override|open|pub(?:\([^)]*\))?|"
    r"unsafe|extern|const|sealed|data|virtual|inline)\s+)*"
    r"(?:(?:function\*?|class|interface|struct|enum|trait|impl|fn|func|fun|def|module|namespace|protocol|type|object)\b\s*[\w(<*&]"
    r"|(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>"
    r"|[\w<>\[\],.?*&: ]+\s+[*&]?\w+\s*\([^;]*\)\s*(?:const\s*)?(?:throws\s+[\w, ]+)?(?::\s*[^{;=]+)?\{\s*$)")
NOT_DEFINITION = re.compile(r"^\s*(?:if|for|while|switch|return|else|catch|do|try|throw|new|await)\b")


def only_text(paths: list[str]) -> bool:
    """Whether only people read what was changed."""
    return bool(paths) and all(TEXTS.search(path) for path in paths)


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def tracked(tree: Path) -> list[str]:
    """Tracked files worth reading: no secrets, no generated or vendored files, no binaries by name."""
    paths = git_out(["-c", "core.quotePath=false", "ls-files"], tree, timeout=60)[1].splitlines()
    return [path for path in paths if not (SKIPPED_NAMES.search(path) or is_secret(path)
                                           or SKIPPED_DIRS & set(path.split("/")[:-1]))]


def terms(text: str) -> list[str]:
    """The request's telling words, the most frequent first: identifiers whole, and the words inside them."""
    found: Counter = Counter()
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text):
        pieces = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", word)
        for piece in {word.lower(), *(p.lower() for p in pieces if len(p) > 3)}:
            if piece not in STOP and len(piece) > 2:
                found[piece] += 2 if len(pieces) > 1 and piece == word.lower() else 1
    return [word for word, _ in found.most_common(MAX_TERMS)]


def rank(tree: Path, text: str, files: list[str]) -> list[str]:
    """The files the text is about, best first. A path the text names outranks every search hit."""
    known = set(files)
    score: dict[str, float] = defaultdict(float)
    names = {path.rsplit("/", 1)[-1].lower(): path for path in files}
    for said in re.findall(r"[\w./-]+\.\w+|[\w-]+/[\w./-]+", text):
        said = said.strip("./") if said not in known else said
        if said in known:
            score[said] += 1000
        elif said.lower() in names:
            score[names[said.lower()]] += 500
    for term in terms(text):
        hits = {}
        for line in git_out(["-c", "core.quotePath=false", "grep", "-I", "-c", "-i", "-F", "-e", term], tree,
                            timeout=30)[1].splitlines():
            path, _, count = line.rpartition(":")
            if path in known and count.isdigit():
                hits[path] = int(count)
        in_path = {path for path in files if term in path.lower()}
        rare = math.log((len(files) + 1) / (len(hits.keys() | in_path) + 1)) + 0.1
        for path, count in hits.items():
            score[path] += rare * (1 + math.log(count))
        for path in in_path:
            score[path] += 3 * rare
    return sorted(score, key=lambda path: -score[path])


def read(tree: Path, path: str) -> str:
    """The text of a file, or "" when it is a link, too large, or not text."""
    full = tree / path
    try:
        if full.is_symlink() or full.stat().st_size > MAX_FILE_BYTES:
            return ""
        return full.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def signatures(path: str, text: str) -> list[str]:
    """`<first line>-<last line> <definition>` for Python; `<line> <definition>` for the rest."""
    if path.endswith((".py", ".pyi")):
        try:
            return _python(ast.parse(text), "")
        except (SyntaxError, ValueError, RecursionError):
            pass
    return [f"{number} {line.strip().rstrip('{').strip()[:140]}" for number, line in enumerate(text.splitlines(), 1)
            if len(line) < 400 and DEFINITION.match(line) and not NOT_DEFINITION.match(line)]


def _python(node: ast.AST, indent: str) -> list[str]:
    out = []
    for item in getattr(node, "body", []):
        if isinstance(item, ast.ClassDef):
            bases = ", ".join(ast.unparse(base) for base in item.bases)
            out.append(f"{item.lineno}-{item.end_lineno} {indent}class {item.name}" + (f"({bases})" if bases else ""))
            out += _python(item, indent + "  ")
        elif isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            returns = f" -> {ast.unparse(item.returns)}" if item.returns else ""
            out.append(f"{item.lineno}-{item.end_lineno} {indent}def {item.name}({ast.unparse(item.args)}){returns}"[:200])
    return out


def related_tests(tree: Path, sources: list[str], files: list[str]) -> list[str]:
    """Test files named after one of `sources`, or that mention its module name; the named ones first."""
    tests = [path for path in files if is_test(path)]
    named, mention = [], []
    for source in sources:
        stem = source.rsplit("/", 1)[-1].split(".")[0]
        if len(stem) < 3 or stem in ("index", "main", "mod", "lib", "__init__"):
            continue
        for test in tests:
            if stem.lower() in test.rsplit("/", 1)[-1].lower():
                named.append(test)
            elif re.search(rf"\b{re.escape(stem)}\b", read(tree, test)):
                mention.append(test)
    return list(dict.fromkeys(named + mention))


def describe(tree: Path, path: str, limit: int = 40) -> str:
    text = read(tree, path)
    found = signatures(path, text)
    more = [f"  ... {len(found) - limit} more definitions"] if len(found) > limit else []
    return "\n".join([f"{path} ({len(text.splitlines())} lines)", *(f"  {line}" for line in found[:limit]), *more])


def cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending at a line, with a note where something was left out."""
    if len(text) <= limit:
        return text
    kept = text[:limit].rsplit("\n", 1)[0]
    return f"{kept}\n... ({len(text) - len(kept)} more characters left out)"


def fill(blocks: list[str], limit: int) -> str:
    """Whole blocks, in order, as long as they fit."""
    out, size = [], 0
    for block in blocks:
        if size + len(block) > limit and out:
            break
        out.append(cut(block, limit))
        size += len(block)
    return "\n\n".join(out)


def conventions(tree: Path, notes: list[str], limit: int = 7000) -> str:
    """The project's own instructions to whoever works on it, and how its recent commits read."""
    parts = ["Project rules:\n" + "\n".join(f"- {note}" for note in notes)] if notes else []
    for name in CONVENTION_FILES:
        if text := read(tree, name).strip():
            parts.append(f"{name}:\n{cut(text, limit // 2)}")
    subjects = git_out(["log", "--no-merges", "-6", "--format=- %s"], tree)[1]
    parts.append(f"Recent commit subjects:\n{subjects}")
    return fill(parts, limit)


def overview(tree: Path, request: str, limit: int = 14000) -> str:
    """For the planner: where files live, and the files the request seems to be about."""
    files = tracked(tree)
    folders = Counter("/".join(path.split("/")[:2]) if path.count("/") > 1 else path.split("/")[0] if "/" in path else "."
                      for path in files)
    layout = "\n".join(f"{name}/ ({count} files)" if name != "." else f"root ({count} files)"
                       for name, count in sorted(folders.items())[:60])
    ranked = rank(tree, request, files)[:14]
    tests = [path for path in related_tests(tree, [p for p in ranked if not is_test(p)][:6], files) if path not in ranked]
    listed = "\n".join(files) if len(files) <= 80 else layout
    return (f"## Files in the repository\n{listed}\n\n## Files that match the request best\n"
            + fill([describe(tree, path, 25) for path in ranked], limit)
            + ("\n\n## Tests near them\n" + "\n".join(tests[:12]) if tests else ""))


def for_builder(tree: Path, task: str, scope: list[str], in_scope: Callable[[str, list[str]], bool], notes: list[str],
                full: bool = False) -> str:
    """The pack a builder starts with. `full`, used after small packs have failed, adds the whole text of the files in
    scope and of their tests, and looks further afield."""
    files = tracked(tree)
    mine = [path for path in files if in_scope(path, scope)]
    ranked = [path for path in rank(tree, task, files) if path not in mine]
    tests = related_tests(tree, [path for path in mine if not is_test(path)], files)
    near = [path for path in dict.fromkeys(tests + ranked) if path not in mine][:24 if full else 10]
    parts = [f"## How this project works\n{conventions(tree, notes, 14000 if full else 7000)}"]
    if mine:
        parts.append("## Files in your scope\n" + fill([describe(tree, path) for path in mine], 14000 if full else 9000))
    if near:
        parts.append("## Files near them, for reading\n"
                     + fill([describe(tree, path, 40 if full else 15) for path in near], 20000 if full else 7000))
    if full:
        whole = [f"### {path}\n```\n{text}\n```" for path in [*mine, *tests[:4]] if (text := read(tree, path))]
        if whole:
            parts.append("## Their full text\n" + fill(list(dict.fromkeys(whole)), 160_000))
    return "\n\n".join(parts)
