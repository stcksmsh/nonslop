"""Reads JavaScript and TypeScript as far as ranking, planting faults and splicing need it: tokens and top-level
definitions. There is no real parser here, so code that is laid out in an unusual way is left alone, not guessed at."""
import dataclasses
import random
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

DRIVER = Path(__file__).resolve().parent / "jsdriver.mjs"
TOKEN = re.compile(r"""
    (?P<space>\s+)
  | (?P<comment>//[^\n]*|/\*.*?\*/|\A\#![^\n]*)
  | (?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')
  | (?P<number>0[xXbBoO][\da-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?)
  | (?P<name>[A-Za-z_$\#@][\w$]*)
  | (?P<mark>>>>=|\.\.\.|===|!==|\*\*=|<<=|>>=|>>>|&&=|\|\|=|\?\?=|=>|==|!=|<=|>=|&&|\|\||\?\?|\?\.|\+\+|--|\+=|-=|\*=|/=
      |%=|&=|\|=|\^=|<<|>>|\*\*|.)
""", re.VERBOSE | re.DOTALL)
REGEX = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
VALUE_ENDS = {")", "]", "}"}
BEFORE_REGEX = {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do", "yield", "await"}
OPENING = re.compile(r"(?:export\s+)?(?:default\s+)?(?:(?:async\s+)?function\b\s*\*?\s*(?P<function>[\w$]+)"
                     r"|(?:abstract\s+)?class\s+(?P<class>[\w$]+)"
                     r"|(?:const|let|var)\s+(?P<value>[\w$]+)\s*(?::[^=\n]+)?=\s*(?:async\s*)?"
                     r"(?:function\b|\([^\n]*=>|\($|[\w$]+\s*=>))")
OUTSIDE = {"child_process": "starts other programs", "fetch": "uses the network", "http": "uses the network",
           "https": "uses the network", "net": "uses the network", "axios": "uses the network",
           "worker_threads": "uses threads", "document": "needs a browser", "window": "needs a browser",
           "localStorage": "needs a browser", "XMLHttpRequest": "uses the network", "WebSocket": "uses the network"}
SWAPS = {"<": "<=", ">": ">=", "<=": "<", ">=": ">", "===": "!==", "!==": "===", "==": "!=", "!=": "==",
         "&&": "||", "||": "&&", "??": "&&", "+": "-", "-": "+", "*": "/", "/": "*", "%": "*", "++": "--", "--": "++",
         "+=": "-=", "-=": "+=", "*=": "/=", "true": "false", "false": "true", "break": "continue",
         "continue": "break"}
KINDS = {**dict.fromkeys(("<", ">", "<=", ">="), "boundary"), **dict.fromkeys(("===", "!==", "==", "!="), "comparison"),
         **dict.fromkeys(("&&", "||", "??"), "logic"), **dict.fromkeys(("true", "false"), "constant"),
         **dict.fromkeys(("break", "continue"), "loop exit")}
CALLS = {"push": "unshift", "unshift": "push", "shift": "pop", "pop": "shift", "min": "max", "max": "min",
         "floor": "ceil", "ceil": "floor", "some": "every", "every": "some", "indexOf": "lastIndexOf",
         "startsWith": "endsWith", "endsWith": "startsWith", "toLowerCase": "toUpperCase",
         "toUpperCase": "toLowerCase", "trim": "trimEnd", "filter": "map"}


@dataclasses.dataclass
class Token:
    kind: str
    text: str
    start: int
    line: int

    @property
    def end(self) -> int:
        return self.start + len(self.text)


def template_end(source: str, start: int) -> int:
    """Where the template literal that starts here ends, with the code inside its ${...}."""
    at = start + 1
    while at < len(source):
        if source[at] == "\\":
            at += 2
        elif source[at] == "`":
            return at + 1
        elif source.startswith("${", at):
            depth, at = 1, at + 2
            while at < len(source) and depth:
                if source[at] == "`":
                    at = template_end(source, at)
                    continue
                match = TOKEN.match(source, at)
                if match and match.lastgroup in ("string", "comment"):  # a bracket in there is only text
                    at = match.end()
                    continue
                depth += {"{": 1, "}": -1}.get(source[at], 0)
                at += 1
        else:
            at += 1
    raise ValueError("a template literal that does not end")


def tokens(source: str) -> list[Token]:
    """Everything but white space, comments included."""
    found, at, line = [], 0, 1
    last: Token | None = None
    while at < len(source):
        after_value = last is not None and (last.kind in ("string", "number", "regex", "template") or
                                            last.text in VALUE_ENDS or
                                            (last.kind == "name" and last.text not in BEFORE_REGEX))
        if source[at] == "`":
            kind, text = "template", source[at:template_end(source, at)]
        elif source[at] == "/" and not after_value and (match := REGEX.match(source, at)):
            kind, text = "regex", match.group()
        else:
            match = TOKEN.match(source, at)
            kind, text = (str(match.lastgroup), match.group()) if match else ("mark", source[at])
        if kind != "space":
            token = Token(kind, text, at, line)
            found.append(token)
            if kind != "comment":
                last = token
        line += text.count("\n")
        at += len(text)
    return found


def code_of(source: str) -> list[Token]:
    return [token for token in tokens(source) if token.kind != "comment"]


@dataclasses.dataclass
class Definition:
    name: str
    line: int
    end_line: int
    start: int
    end: int
    tokens: list[Token]


def closing(code: list[Token], at: int) -> int:
    """Index of the token that ends the definition starting at `at`: its last bracket, or a `;` outside brackets."""
    depth, body = 0, False
    for index in range(at, len(code)):
        text = code[index].text
        if text in ("(", "[", "{"):
            depth += 1
        elif text in VALUE_ENDS:
            depth -= 1
            follows = code[index + 1] if index + 1 < len(code) else None
            if not depth and text == "}" and (follows is None or follows.line > code[index].line or follows.text == ";"):
                return index + (follows is not None and follows.text == ";")
        elif text == "=>" and not depth:
            body = True
        elif not depth and text == ";":
            return index
        elif body and not depth and index + 1 < len(code) and code[index + 1].line > code[index].line \
                and code[index + 1].text not in (".", "?.", "?", ":", "&&", "||", "??", "+", "-", "{", "("):
            return index
    raise ValueError(f"line {code[at].line}: cannot see where this definition ends")


def definitions(source: str) -> dict[str, Definition]:
    """Functions and classes that start at the left edge of the file."""
    code, found = code_of(source), {}
    text = source.splitlines(keepends=True)
    index = 0
    while index < len(code):
        first = code[index]
        line = text[first.line - 1]
        if first.start and source[first.start - 1] != "\n":
            index += 1
            continue
        match = OPENING.match(line.rstrip("\n"))
        if not match:
            index += 1
            continue
        last = closing(code, index)
        name = next(value for value in match.groupdict().values() if value)
        ends = code[last]
        found[name] = Definition(name, first.line, ends.line + ends.text.count("\n"), first.start, ends.end,
                                 code[index:last + 1])
        index = last + 1
    return found


def exported(source: str) -> set[str]:
    """Names other files can import."""
    names = set(re.findall(r"^export\s+(?:default\s+)?(?:async\s+)?(?:abstract\s+)?(?:function\s*\*?|class|const|let|var)"
                           r"\s+([\w$]+)", source, re.MULTILINE))
    names |= set(re.findall(r"^(?:module\.)?exports\.([\w$]+)\s*=", source, re.MULTILINE))
    for inside in re.findall(r"^(?:export|module\.exports\s*=)\s*\{([^}]*)\}", source, re.MULTILINE):
        names |= {re.split(r"\s+as\s+|:", item.strip())[0] for item in inside.split(",") if item.strip()}
    names |= set(re.findall(r"^(?:export\s+default|module\.exports\s*=)\s+([\w$]+)\s*;?\s*$", source, re.MULTILINE))
    return names


def changed(old: str, new: str) -> set[str]:
    """Definitions whose code differs; "" when code outside every definition does."""
    def parts(source: str) -> dict[str, list[str]]:
        known = definitions(source)
        found = {name: [token.text for token in each.tokens] for name, each in known.items()}
        spans = [(each.start, each.end) for each in known.values()]
        found[""] = [token.text for token in code_of(source) if not any(a <= token.start < b for a, b in spans)]
        return found
    before, after = parts(old), parts(new)
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def reaching(source: str, names: set[str]) -> set[str]:
    known = definitions(source)
    if "" in names:
        return set(known)
    found = names & known.keys()
    while more := {name for name, each in known.items() if name not in found
                   and found & {token.text for token in each.tokens if token.kind == "name"}}:
        found |= more
    return found


def keeps_state(source: str) -> bool:
    """Whether the module holds something at its top level that a call could change."""
    return bool(re.search(r"^(?:export\s+)?(?:let|var)\s|^(?:export\s+)?const\s+[\w$]+\s*(?::[^=\n]+)?=\s*(?:\[|\{|new\s)",
                          source, re.MULTILINE))


def shapes(source: str) -> dict[str, str]:
    """Named object types and unions of the file, on one line each, so that a parameter can be spelled out."""
    found = {}
    for match in re.finditer(r"^(?:export\s+)?(?:interface\s+([\w$]+)[^{\n]*(?=\{)|type\s+([\w$]+)\s*=\s*(?=[\w{\"'|]))", source,
                             re.MULTILINE):
        depth, line, text = 0, 1, []
        for token in code_of(source[match.end():]):
            if token.text == ";" and not depth or not depth and text and token.text in ("export", "function", "const", "type",
                                                                                         "interface", "class", "import"):
                break
            depth += {"{": 1, "}": -1}.get(token.text, 0)
            if text and token.line > line and text[-1] not in ("{", ";", ",", "|", "&", ":", "<") and token.text not in ("}", "|"):
                text.append(";")
            text.append(token.text)
            line = token.line
            if token.text == "}" and not depth:
                break
        found[match.group(1) or match.group(2)] = " ".join(text)
    return found


def spelled_out(text: str, known: dict[str, str]) -> str:
    for _ in range(3):  # types that name other types; a type that names itself stops here
        text = re.sub(r"(?<![\w$.])[A-Z][\w$]*(?=\s*(?:[;,|)}>\[]|$))", lambda match: known.get(match.group(), match.group()), text)
    return text


def constructor_and_methods(definition: Definition) -> dict[str, list[Token]]:
    """Tokens of each method from its name on."""
    code, found, depth = definition.tokens, {}, 0
    for index, token in enumerate(code[:-1]):
        depth += {"{": 1, "(": 1, "[": 1}.get(token.text, 0) - (token.text in VALUE_ENDS)
        if depth == 1 and token.kind == "name" and code[index + 1].text == "(" and code[index - 1].text not in ("=", ".", "new"):
            found[token.text] = code[index:]
    return found


def parameters(code: list[Token]) -> list[str]:
    """What the author wrote for each parameter, with its TypeScript type."""
    found, depth, current = [], 0, []
    start = next((index for index, token in enumerate(code) if token.text == "("), None)
    if start is None:
        return []
    for token in code[start + 1:]:
        if token.text in ("(", "[", "{", "<"):
            depth += 1
        elif token.text in (")", "]", "}", ">"):
            if not depth:
                break
            depth -= 1
        if token.text == "," and not depth:
            found.append(" ".join(current))
            current = []
        else:
            current.append(token.text)
    return [*found, " ".join(current)] if current else found


# ---- ranking


def lines_of(code: list[Token]) -> set[int]:
    return {line for token in code for line in range(token.line, token.line + token.text.count("\n") + 1)}


def repeats(source: str) -> list[tuple[int, int, str]]:
    """Runs of at least four lines that come again with other names and values."""
    rows: dict[int, list[str]] = defaultdict(list)
    for token in code_of(source):
        rows[token.line].append(token.kind if token.kind in ("name", "string", "number") and
                                token.text not in BEFORE_REGEX | {"if", "for", "while", "const", "let", "var"} else token.text)
    order = [line for line in sorted(rows) if len(rows[line]) > 2]
    shapes = [" ".join(rows[line]) for line in order]
    seen: dict[tuple, int] = {}
    found, at = [], 0
    while at + 4 <= len(order):
        window = tuple(shapes[at:at + 4])
        first = seen.setdefault(window, at)
        if first + 4 > at:
            at += 1
            continue
        size = 4
        while at + size < len(order) and first + size < at and shapes[first + size] == shapes[at + size]:
            size += 1
        found.append((order[at], size - 1, f"same shape as line {order[first]}"))
        at += size
    return found


def long_winded(source: str) -> Iterator[tuple[int, int, str]]:
    patterns = [(r"\bif\s*\([^\n]*\)\s*\{?\s*return true;?\s*\}?\s*(?:else\s*\{?\s*)?return false", 2,
                 "returns true or false for a condition that is already one"),
                (r"\b(?:const|let|var)\s+[\w$]+(?:\s*:[^=\n]+)?\s*=\s*\[\];?\s*(?:for\s*\([^\n]*\)|[\w$.]+\.forEach\([^\n]*)"
                 r"\s*\{?\s*[\w$]+\.push\([^\n]*\);?\s*\}", 2, "a loop that only fills an array"),
                (r"\b(?:const|let|var)\s+([\w$]+)\s*=[^\n]+\n\s*return \1;?\s*\n", 1,
                 "a name only for the value returned on the next line"),
                (r"\bfor\s*\((?:let|var)\s+(\w+)\s*=\s*0;\s*\1\s*<\s*[\w$.]+\.length;", 1,
                 "a loop over positions instead of items")]
    for pattern, saves, what in patterns:
        for match in re.finditer(pattern, source):
            yield source.count("\n", 0, match.start()) + 1, saves, what


def parts(source: str, smallest: int) -> list[tuple[str, int, int, list, str, list[str]]]:
    """(name, line, lines, hints, safety, reasons) for every exported definition that is long enough."""
    public, hints, found = exported(source), [*repeats(source), *long_winded(source)], []
    for name, each in definitions(source).items():
        lines = lines_of(each.tokens)
        if len(lines) < smallest:
            continue
        words = {token.text.strip("'\"") for token in each.tokens if token.kind in ("name", "string")}
        reasons = sorted({why for word, why in OUTSIDE.items() if word in words})
        level = "low" if reasons else "medium"
        if name not in public and not (reaching(source, {name}) & public):
            reasons.append("no export leads to it, so it cannot be compared")
            level = "low"
        found.append((name, each.line, len(lines), sorted(h for h in hints if h[0] in lines), level, reasons))
    return found


# ---- comparing


def faults(source: str, names: set[str], typed: bool, most: int, seed: int) -> list[dict]:
    """The module with one small mistake each, spread evenly over kinds of mistake."""
    known = definitions(source)
    groups: dict[str, list[tuple[Token, str]]] = defaultdict(list)
    for name in sorted(names & known.keys()):
        code = known[name].tokens
        for index, token in enumerate(code):
            before = code[index - 1].text if index else ""
            for kind, other in changes(token, before, code[index + 1].text if index + 1 < len(code) else "", typed):
                groups[kind].append((token, other))
    order = random.Random(seed)
    for group in groups.values():
        order.shuffle(group)
    found = []
    while groups and len(found) < most:
        for kind in list(groups)[:most - len(found)]:
            token, other = groups[kind].pop()
            if not groups[kind]:
                del groups[kind]
            owner = next(n for n, d in known.items() if d.start <= token.start < d.end)
            line = source.splitlines()[token.line - 1].strip()
            found.append({"text": source[:token.start] + other + source[token.end:], "line": token.line, "in": owner,
                          "kind": kind, "before": f"{token.text}   in   {line[:80]}", "after": other or "nothing"})
    return found


def changes(token: Token, before: str, after: str, typed: bool) -> Iterator[tuple[str, str]]:
    text = token.text
    if token.kind == "mark":
        type_mark = typed and text in "<>"
        sign = text in "+-" and (before in ("(", "=", ",", "return", ":", "?", "[") or before in SWAPS)
        if text in SWAPS and not type_mark and not sign:
            yield KINDS.get(text, "arithmetic"), SWAPS[text]
        elif text == "!" and after != "=":
            yield "logic", ""
    elif token.kind in ("number", "string"):
        in_a_type = typed and (before in ("|", ":") or before == "<" and token.kind == "string")
        if not in_a_type and before != "from":
            yield from other_values(token)
    elif token.kind == "name" and text in SWAPS and before != ".":
        yield KINDS[text], SWAPS[text]
    elif token.kind == "name" and text in CALLS and before == "." and after == "(":
        yield "other method", CALLS[text]


def other_values(token: Token) -> Iterator[tuple[str, str]]:
    text = token.text
    if token.kind == "string":
        yield "text", f"{text[:-1]}~{text[-1]}" if len(text) > 2 else f"{text[0]}~{text[0]}"
    elif text.isdigit():
        yield "constant", str(int(text) + 1)
        if text != "0":
            yield "constant", str(int(text) - 1)


def literals(source: str) -> list:
    """Strings and numbers written in the code."""
    found: dict = {}
    for token in code_of(source):
        if token.kind == "string" and len(token.text) < 80:
            found[token.text[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape", "replace")] = None
        elif token.kind == "number" and re.fullmatch(r"\d+(\.\d+)?", token.text):
            found[float(token.text) if "." in token.text else int(token.text)] = None
        elif token.kind == "regex":
            found |= dict.fromkeys(re.findall(r"[A-Za-z0-9]+|[^\w\s\\\[\](){}^$*+?|/]", token.text))
    return list(found)[:200]


def node_flags() -> list[str]:
    """What this machine's node needs to read TypeScript; ValueError without a node that is new enough."""
    try:
        version = subprocess.run(["node", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"comparing JavaScript needs node: {error}") from error
    major, minor = (int(part) for part in version.lstrip("v").split(".")[:2])
    if major < 20:
        raise ValueError(f"comparing JavaScript needs node 20 or newer, this is {version}")
    typed = ["--experimental-transform-types"] if (major, minor) >= (22, 7) else []
    return [*typed, "--no-warnings"]


def types(source: str, called: list[str]) -> dict[str, list[str]]:
    known, named, found = definitions(source), shapes(source), {}
    for name in called:
        if name not in known:
            continue
        if known[name].tokens[0].text == "class" or "class" in [token.text for token in known[name].tokens[:4]]:
            methods = constructor_and_methods(known[name])
            found |= {f"{name}.{method}": parameters(code) for method, code in methods.items() if method != "constructor"}
            found[name] = parameters(methods["constructor"]) if "constructor" in methods else []
        else:
            found[name] = parameters(known[name].tokens)
    return {name: [spelled_out(text, named) for text in texts] for name, texts in found.items()}


def job(old: str, new: str | None, path: str, focus: set[str] | None, settings: dict) -> dict:
    """What jsdriver.mjs needs; ValueError when the change cannot be reached from outside."""
    names = changed(old, new) if new is not None else (focus or set(definitions(old)))
    if not names:
        raise ValueError("the two versions have the same code; only comments or layout differ")
    reach = reaching(old, names) | (reaching(new, names) if new is not None else set())
    called = sorted(reach & exported(old))
    if not called:
        raise ValueError("no export of this file leads to the changed code: " + ", ".join(sorted(names)))
    typed = Path(path).suffix in (".ts", ".mts")
    known = definitions(old)
    return {"path": path, "called": called, "changed": sorted(name or "(module level)" for name in names),
            "types": types(old, called) if typed else {},
            "literals": literals(old), "state": keeps_state(old) or (new is not None and keeps_state(new)),
            "own_type_errors": "new TypeError" in old or "new RangeError" in old,
            "faults": faults(old, names if "" not in names else set(known), typed, settings["mutants"], settings["seed"]),
            **settings}
