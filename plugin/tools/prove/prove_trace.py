"""Changed copies of a source file that tell whether a proof really runs it, and does not only look at its text.

`traced` leaves a sign when a function is entered, `loaded` when a script starts or a module is loaded. `spoiled` cannot
be loaded or compiled at all, so a proof that still says the same never used the file.
"""
import ast
import re
from pathlib import PurePath
from typing import NamedTuple

# A statement that leaves the sign and changes nothing else. The sign is a file of that name in /tmp, or the name printed,
# where writing a file would need an import. Functions are found by their opening brace, but for Python and Ruby.
JAVA = 'try {{ new java.io.File("/tmp/{0}").createNewFile(); }} catch (java.io.IOException {0}) {{ }}'
SCRIPT = ('{{ const p = Reflect.get(globalThis, "process"); if (p.getBuiltinModule) p.getBuiltinModule("fs").writeFileSync('
          '"/tmp/{0}", ""); else p.stderr.write("\\n{0}\\n"); }}')
C = '__builtin_printf("\\n%s\\n", "{0}");'
SIGNS = {
    **dict.fromkeys((".py", ".pyi"), '__import__("os").close(__import__("os").open("/tmp/{0}", 65))'),
    ".rb": 'File.write("/tmp/{0}", "")',
    **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"), SCRIPT),
    ".go": 'println("{0}");',
    ".rs": 'let _ = std::fs::write("/tmp/{0}", b"");',
    ".java": JAVA, ".kt": 'java.io.File("/tmp/{0}").createNewFile();', ".scala": 'new java.io.File("/tmp/{0}").createNewFile();',
    ".cs": 'System.IO.File.WriteAllText("/tmp/{0}", "");',
    ".php": '\\file_put_contents("/tmp/{0}", "");',
    **dict.fromkeys((".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh"), C),
}
# Languages whose functions this cannot mark. All other files are taken for data, which a program can only load.
UNMARKED = frozenset((".sh", ".bash", ".zsh", ".fish", ".ps1", ".swift", ".m", ".mm", ".ex", ".exs", ".erl", ".hs", ".lua", ".pl",
                      ".pm", ".r", ".jl", ".dart", ".vue", ".svelte", ".astro", ".clj", ".cljs", ".zig", ".nim", ".ml", ".mli",
                      ".fs", ".vb", ".groovy", ".cr", ".d", ".sol", ".asm", ".s", ".pyx"))
SHELL_SIGN = ": > /tmp/{0}"
# What has to stay first in a script: "use strict", the namespace, the line that names the program.
STARTS = {
    **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"), re.compile(
        r"(?:#![^\n]*\n)?(?:\s|//[^\n]*\n|/\*.*?\*/|(?:'use \w+'|\"use \w+\")[ \t]*;?)*", re.DOTALL)),
    ".php": re.compile(r"(?:#![^\n]*\n)?\s*<\?php\b(?:\s|(?://|#)[^\n]*\n|/\*.*?\*/|declare\s*\([^)]*\)\s*;|namespace\s[^;{]+;)*",
                       re.DOTALL),
    **dict.fromkeys((".rb", ".sh", ".bash", ".zsh"), re.compile(r"(?:#[^\n]*\n)*")),
}
LONG_QUOTES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".php")  # 'text', not only one character


class Function(NamedTuple):
    first: int  # its first and last line
    last: int
    body: int  # the line where its body starts
    at: int  # where the sign belongs in the text, and what stands before and after it there
    before: str
    after: str


KEYWORD = re.compile(r"\b(?:func|fn|fun|function|def)\b")
BODY = re.compile(r"(?:[\w$>\]]\s*\(\)[^()=]*|=>\s*|->\s*)$")
NO_BODY = re.compile(r"\b(?:if|for|foreach|while|switch|catch|match|when|select|using|lock|synchronized|with|class|interface|"
                     r"struct|enum|union|record|trait|impl|object|namespace|module|new|return)\b")
REGEX = r"|(?:(?<=[=(,:;!&|?{\[])|(?<=return))[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/"
# The start of a line that begins a statement, and what the text before it ends with where the statement goes on.
NEW_LINE = re.compile(r"\n[^\S\n]*(?![:=.,|&?<>-]|(?:throws|where|const|noexcept|override|final)\b)(?=\S)")
GOES_ON = re.compile(r"\b(?:where|throws)\b|[,=&|+>:?-]\s*$")
TYPE_ONLY = re.compile(r"(?:\b(?:interface|struct)|[:|&<])\s*$")


def _masked(text: str, suffix: str) -> str:
    """The text with strings and comments blanked, so that a brace is a brace."""
    single = r"'(?:\\.|[^'\\\n])*'" if suffix in LONG_QUOTES else r"'(?:\\[^'\n]*|[^'\\\n])'"
    quoted = r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|' + single
    more = r"|#[^\n\[]*" if suffix == ".php" else REGEX if suffix in LONG_QUOTES else ""
    return re.sub(quoted + more, lambda m: re.sub(r"[^\n]", " ", m[0]), text,
                  flags=re.DOTALL)


def _is_function(head: str) -> bool:
    if keyword := KEYWORD.search(head):
        return "const" not in head[:keyword.start()].split()
    return bool(BODY.search(head)) and (head.rstrip().endswith(("=>", "->")) or not NO_BODY.search(head))


def _with_braces(text: str, suffix: str) -> list[Function]:
    def place(start: int, end: int, brace: int) -> Function:
        # A constructor in Java has to call the other one first.
        other = re.compile(r"\s*(?:super|this)\s*\([^;{}]*\)\s*;").match(text, brace + 1) if suffix == ".java" else None
        first, last, body = (text.count("\n", 0, at) + 1 for at in (start, end, brace))
        # A line that holds the brace and not the end belongs to the function's head.
        return Function(first, last, body + (last > body), other.end() if other else brace + 1, " ", " ")

    masked, found = _masked(text, suffix), []
    frames = [("", 0, 0, False)]  # what stands before the bracket, where that begins, where the bracket is, is it a function
    head, begin = "", 0
    for match in re.finditer(r"[()\[\]{};]|[^()\[\]{};]+", masked):
        token, at = match[0], match.start()
        if token in "([{":
            type_only = token == "{" and bool(TYPE_ONLY.search(head))
            frames.append((head + ("T" if type_only else ""), begin, at,
                           token == "{" and not type_only and _is_function(head)))
            head, begin = "", at + 1
        elif token in ")]}":
            if len(frames) == 1:
                return []  # the brackets do not match: this text was not understood
            before, started, opened, function = frames.pop()
            if function:
                found.append(place(started, at, opened))
            if token == "}" and not before.endswith("T"):
                head, begin = "", at + 1
            else:
                head, begin = before + {")": "()", "]": "[]", "}": ""}[token], started
        elif token == ";":
            head, begin = "", at + 1
        else:
            used = 0
            for line in NEW_LINE.finditer(token):
                if not GOES_ON.search(head + token[used:line.start()]):
                    head, used = "", line.end()
            if not head.strip():
                begin = at + used + len(token[used:]) - len(token[used:].lstrip())
            head += token[used:]
    return found if len(frames) == 1 else []


def _python(text: str) -> list[Function]:
    rows, found = text.splitlines(keepends=True), []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = node.body[1:] if ast.get_docstring(node, clean=False) is not None and len(node.body) > 1 else node.body
        row = min([body[0].lineno, *(mark.lineno for mark in getattr(body[0], "decorator_list", []))])
        before = rows[row - 1].encode()[:body[0].col_offset].decode()
        found.append(Function(
            min([node.lineno, *(mark.lineno for mark in node.decorator_list)]), node.end_lineno or row, row,
            # On a line of its own where it can be: what follows may be an `if` or a `for`.
            sum(map(len, rows[:row - 1])) + len(before), "", "; " if before.strip(" \t\f") else f"\n{before}"))
    return found


def _ruby(text: str) -> list[Function]:
    rows, found, at = text.split("\n"), [], 0
    for number, row in enumerate(rows, 1):
        at += len(row) + 1
        start = re.match(r"([ \t]*)def\s+(?!.*\)?\s*=\s)[^#;]*$", row)
        if start and row.count("(") == row.count(")"):
            end = next((n for n in range(number + 1, len(rows) + 1) if re.match(rf"{start[1]}end\b", rows[n - 1])), number)
            found.append(Function(number, end, number + 1, at - 1, f"\n{start[1]}  ", ""))
    return found


def _functions(text: str, path: str) -> list[Function]:
    suffix = PurePath(path).suffix.lower()
    if suffix not in SIGNS:
        return []
    if suffix in (".py", ".pyi"):
        return _python(text) if parses(text, path) else []
    return _ruby(text) if suffix == ".rb" else _with_braces(text, suffix)


def parses(text: str, path: str) -> bool:
    """False for a Python file that no Python can load."""
    if path.endswith(".py"):
        try:
            ast.parse(text)
        except (SyntaxError, ValueError):
            return False
    return True


def traced(text: str, path: str, lines: set[int], sign: str) -> str | None:
    """`text` with a sign in every function that holds one of `lines`, or None when there is none to be found."""
    places = {(function.at, function.before, function.after) for function in _functions(text, path)
              if any(function.first <= line <= function.last for line in lines)}
    for at, before, after in sorted(places, reverse=True):
        text = f"{text[:at]}{before}{SIGNS[PurePath(path).suffix.lower()].format(sign)}{after}{text[at:]}"
    return text if places else None


def loaded(text: str, path: str, sign: str) -> str | None:
    """`text` with a sign for the moment it is loaded, or None for a language that has no such moment."""
    suffix = PurePath(path).suffix.lower()
    if suffix == ".py" and parses(text, path):
        rest = [node for node in ast.parse(text).body if not isinstance(node, ast.ImportFrom) or node.module != "__future__"]
        rest = rest[1:] if ast.get_docstring(ast.parse(text)) is not None else rest
        if not rest:
            return None
        row = min([rest[0].lineno, *(mark.lineno for mark in getattr(rest[0], "decorator_list", []))])
        at = sum(map(len, text.splitlines(keepends=True)[:row - 1]))
    elif suffix in STARTS:
        start = STARTS[suffix].match(text)
        at = start.end() if start else 0
    else:
        return None
    return f"{text[:at]}{SIGNS.get(suffix, SHELL_SIGN).format(sign)}\n{text[at:]}"


def spoiled(text: str) -> str:
    """`text` as no program can load it."""
    start = re.match(r"(?:#![^\n]*\n)?\s*<\?php\b", text)
    place = start.end() if start else 0
    return f"{text[:place]}\n<<<<<<< spoiled\n{text[place:]}"
