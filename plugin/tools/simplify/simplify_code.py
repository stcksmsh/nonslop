"""Puts a rewrite into a source file, and says whether it is simpler or only shorter.

Squeezing lines together is not simplifying, so fewer lines are never enough: there has to be less code in them, and
nothing a reader has to hold in mind may grow."""
import ast
import dataclasses
import io
import itertools
import re
import sys
import textwrap
import tokenize
from collections.abc import Callable, Iterable
from pathlib import Path

import simplify_js
from oldnew import sources

LEAST_SAVED, LEAST_SHARE = 2, 0.05  # lines
SAME_SIZE = 0.98  # of the old amount of code; more than this is the same code in fewer lines
DENSER, EASY_DENSITY = 1.35, 14  # syntax elements in a line
LONG_LINE = 100
EASY_BRANCHES, EASY_DEPTH = 8, 3  # below these a function is easy to follow, whatever the old one had
BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.comprehension, ast.match_case)
BLOCKS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.Match)


class Unusable(ValueError):
    """A rewrite that cannot be used; the text says why, in words the model can act on."""


def is_python(path: str) -> bool:
    return Path(path).suffix == ".py"


# ---- putting a rewrite in


def first_line(node: ast.AST) -> int:
    return min([node.lineno, *(decorator.lineno for decorator in getattr(node, "decorator_list", []))])


def parse(code: str) -> ast.Module:
    try:
        return ast.parse(code)
    except (SyntaxError, ValueError) as error:
        raise Unusable(f"the code is not valid Python: {error}") from error


def text_of(path: str, source: str, name: str) -> str:
    """The code of one definition as it stands in the file, moved to the left edge."""
    if not is_python(path):
        each = simplify_js.definitions(source)[name]
        return source[each.start:each.end]
    node = sources.definitions(ast.parse(source))[name]
    return textwrap.dedent("\n".join(source.splitlines()[first_line(node) - 1:node.end_lineno]))


def indented(code: str, by: int) -> str:
    """Leaves the inside of long strings alone: spaces there would change what they hold. Docstrings move along."""
    tree = parse(code)
    docs = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    inside = {line for node in ast.walk(tree) if isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in docs
              for line in range(node.lineno + 1, node.end_lineno + 1)}
    return "\n".join(" " * by + line if line and number not in inside else line
                     for number, line in enumerate(code.split("\n"), 1))


def checked(name: str, code: str) -> str:
    code = textwrap.dedent(code.strip("\n")).rstrip()
    body = parse(code).body
    short = name.rpartition(".")[2]
    if len(body) != 1 or not isinstance(body[0], sources.DEFINITIONS) or body[0].name != short:
        raise Unusable(f"the code given for {name} has to be exactly the definition of {short}")
    return code


def splice(path: str, source: str, names: list[str], pieces: dict[str, str], imports: Iterable[str] = ()) -> str:
    """The file with the definitions `names` replaced by `pieces`. A helper that `pieces` leaves out is removed, and a
    new one goes in front of names[0], the definition other code calls."""
    lead = names[0]
    if lead not in pieces:
        raise Unusable(f"{lead} is missing; other code calls it, so it has to stay")
    if not is_python(path):
        return splice_js(source, names, pieces, list(imports))
    known, lines = sources.definitions(parse(source)), source.split("\n")
    taken = pieces.keys() & known.keys() - set(names)
    if taken:
        raise Unusable(f"{', '.join(sorted(taken))} is outside the part to rewrite; use another name")
    pieces = {name: checked(name, code) for name, code in pieces.items()}
    column = known[lead].col_offset
    gap = "\n" * (3 if not column else 2)
    added = "".join(indented(pieces[name], column) + gap for name in pieces if name not in known)
    for name in sorted(names, key=lambda name: -known[name].lineno):
        node = known[name]
        start, end = first_line(node) - 1, node.end_lineno
        if name in pieces:
            fresh = [indented(pieces[name], node.col_offset)]
        else:
            fresh = []
            while start and lines[start - 1].strip().startswith("#"):
                start -= 1
            while end < len(lines) and not lines[end].strip():
                end += 1
        lines[start:end] = [added + fresh[0]] if name == lead else fresh
    return with_imports("\n".join(lines).rstrip("\n") + "\n", imports)


def splice_js(source: str, names: list[str], pieces: dict[str, str], imports: list[str]) -> str:
    known = simplify_js.definitions(source)
    if imports:
        raise Unusable("new imports are not taken over for JavaScript; write it without")
    for name, code in pieces.items():
        try:
            found = simplify_js.definitions(code.strip() + "\n")
        except ValueError as error:
            raise Unusable(f"the code given for {name}: {error}") from error
        if set(found) != {name}:
            raise Unusable(f"the code given for {name} has to be exactly the definition of {name}, at the left edge")
        if name not in names and name in known:
            raise Unusable(f"{name} is outside the part to rewrite; use another name")
    added = "".join(code.strip() + "\n\n" for name, code in pieces.items() if name not in known)
    for name in sorted(names, key=lambda name: -known[name].start):
        each, end = known[name], known[name].end
        if name not in pieces:
            end += len(source[end:]) - len(source[end:].lstrip())
        source = source[:each.start] + (added if name == names[0] else "") + pieces.get(name, "").strip() \
            + source[end:]
    return source


def top_imports(tree: ast.Module) -> list[ast.Import | ast.ImportFrom]:
    return [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]


def with_imports(source: str, wanted: Iterable[str]) -> str:
    tree = parse(source)
    present = {ast.unparse(node) for node in top_imports(tree)}
    known = {(alias.name if isinstance(node, ast.Import) else node.module or "").split(".")[0]
             for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    fresh = []
    for line in wanted:
        for node in parse(line.strip()).body:
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                raise Unusable(f"not an import: {line.strip()}")
            modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
            strange = [m for m in modules if m.split(".")[0] not in sys.stdlib_module_names | known]
            if strange or getattr(node, "level", 0):
                raise Unusable(f"{line.strip()} brings in something this file does not use yet; only the standard "
                               "library and what the file already imports are allowed")
            if ast.unparse(node) not in present:
                fresh.append(ast.unparse(node))
    if not fresh:
        return source
    before = top_imports(tree)
    docs = tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant)
    at = before[-1].end_lineno if before else tree.body[0].end_lineno if docs else 0
    lines = source.split("\n")
    return "\n".join([*lines[:at], *dict.fromkeys(fresh), *lines[at:]])


def without_unused_imports(before: str, after: str, used_elsewhere: Callable[[str], bool]) -> str:
    """Drops imports that the rewrite left without a use. One with a comment stays: the comment may say why."""
    used_before, tree = sources.mentions(ast.parse(before)), ast.parse(after)
    listed = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    kept = sources.mentions(tree) | listed
    lines = after.split("\n")
    for node in reversed(top_imports(tree)):
        text = lines[node.lineno - 1:node.end_lineno]
        if any("#" in line for line in text) or ast.unparse(node).startswith("from __future__"):
            continue
        local = {alias: (alias.asname or alias.name).split(".")[0] for alias in node.names}
        idle = [alias for alias, name in local.items()
                if name in used_before and name not in kept and not used_elsewhere(name)]
        if idle:
            node.names = [alias for alias in node.names if alias not in idle]
            lines[node.lineno - 1:node.end_lineno] = [ast.unparse(node)] if node.names else []
    return "\n".join(lines)


# ---- simpler, or only shorter


@dataclasses.dataclass
class Size:
    lines: int  # with code on them
    pieces: int  # syntax nodes, or tokens in JavaScript
    joined: int  # statements that share a line with another one
    longest: int
    depth: int  # of blocks inside each other, the deepest
    branches: int  # in the function that has most
    letters: int  # different names of one letter
    documented: set[str]
    comments: set[str]

    @property
    def density(self) -> float:
        return self.pieces / max(self.lines, 1)


class NoAnnotations(ast.NodeTransformer):
    """Leaving out types would make code smaller without making it simpler."""

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.annotation = None
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.returns = None
        if ast.get_docstring(node) and len(node.body) > 1:
            node.body = node.body[1:]
        return self.generic_visit(node)


def depth(node: ast.AST) -> int:
    """How deep blocks are nested; an elif is as deep as its if."""
    inner = 0
    for child in ast.iter_child_nodes(node):
        elif_ = isinstance(node, ast.If) and isinstance(child, ast.If) and node.orelse == [child]
        inner = max(inner, depth(child) - elif_)
    return inner + isinstance(node, BLOCKS)


def branches(function: ast.AST) -> int:
    return 1 + sum(isinstance(inner, BRANCHES) + (len(inner.values) - 1 if isinstance(inner, ast.BoolOp) else 0)
                   for inner in ast.walk(function))


def comments_in(source: str) -> set[str]:
    return {token.string.strip("# ") for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.COMMENT}


def size(source: str) -> Size:
    tree = ast.parse(source)
    lines = {line for token in tokenize.generate_tokens(io.StringIO(source).readline)
             if token.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
                                   tokenize.ENDMARKER)
             for line in range(token.start[0], token.end[0] + 1)}
    for node in ast.walk(tree):
        if isinstance(node, sources.DEFINITIONS) and ast.get_docstring(node):
            lines -= set(range(node.body[0].lineno, node.body[0].end_lineno + 1))
    starts = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.stmt)]
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | \
        {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
    text = source.splitlines()
    return Size(len(lines), sum(1 for _ in ast.walk(NoAnnotations().visit(ast.parse(source)))),
                len(starts) - len(set(starts)), max(len(text[line - 1]) for line in lines),
                max((depth(f) for f in functions), default=0), max(map(branches, functions), default=0),
                len({name for name in names if len(name) == 1 and name != "_"}),
                {node.name for node in ast.walk(tree) if isinstance(node, sources.DEFINITIONS) and ast.get_docstring(node)
                 and not node.name.startswith("_")}, comments_in(source))


def size_js(source: str) -> Size:
    code = simplify_js.code_of(source)
    text, lines = source.splitlines(), simplify_js.lines_of(code)
    deepest = level = brackets = joined = 0
    for token, after in itertools.pairwise([*code, None]):
        level += {"{": 1, "}": -1}.get(token.text, 0)
        brackets += {"(": 1, ")": -1}.get(token.text, 0)
        deepest = max(deepest, level)
        joined += token.text == ";" and not brackets and after is not None and after.line == token.line \
            and after.text != "}"
    conditions = sum(token.text in ("if", "for", "while", "case", "catch", "&&", "||", "??", "?") for token in code)
    names = {token.text for token in code if token.kind == "name" and len(token.text) == 1 and token.text not in "_$"}
    notes = {token.text.strip("/* \n") for token in simplify_js.tokens(source) if token.kind == "comment"}
    return Size(len(lines), len(code), joined, max((len(text[line - 1]) for line in lines), default=0), deepest,
                conditions, len(names), set(), notes)


def measure(path: str, source: str) -> Size:
    return size(source) if is_python(path) else size_js(source)


def not_simpler(path: str, before: str, after: str) -> list[str]:
    """Reasons why the new text of a part is not a simplification; none when it is one."""
    old, new = measure(path, before), measure(path, after)
    needed = max(LEAST_SAVED, round(old.lines * LEAST_SHARE))
    checks = [
        (old.lines - new.lines < needed,
         f"it has {new.lines} lines of code and the old one {old.lines}; at least {needed} fewer are needed"),
        (new.pieces >= old.pieces * SAME_SIZE,
         f"it holds as much code as before ({new.pieces} syntax elements, {old.pieces} before), only laid out in fewer "
         "lines"),
        (new.joined > old.joined, "it puts several statements on one line"),
        (new.density > max(old.density * DENSER, EASY_DENSITY),
         f"its lines are packed: {new.density:.0f} syntax elements in a line, {old.density:.0f} before"),
        (new.longest > max(old.longest, LONG_LINE), f"its longest line has {new.longest} characters"),
        (new.depth > max(old.depth, EASY_DEPTH), f"its blocks are nested {new.depth} deep, {old.depth} before"),
        (new.branches > max(old.branches, EASY_BRANCHES),
         f"one function has {new.branches} ways through it, the busiest had {old.branches} before"),
        (new.letters > old.letters + 1, f"it uses {new.letters} names of one letter, {old.letters} before"),
        (bool(lost := old.documented - new.documented), f"the docstring of {', '.join(sorted(lost))} is gone")]
    return [reason for failed, reason in checks if failed]


def lost_comments(path: str, before: str, after: str) -> list[str]:
    gone = measure(path, before).comments - measure(path, after).comments
    return sorted(text for text in gone if re.search(r"\w{3}", text))
