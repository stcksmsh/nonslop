"""Write out what a shell command runs in a roundabout way, so a guard can judge it as if typed plainly.

Stdlib only. shellcmd.py reads a command as written; `$F`, `echo ... | sh`, `xargs`, a function's `"$@"`, a
script file the command has just written, `find -exec` and `python3 -c "os.system(...)"` stay unread there.
`plainly` follows those as far as the command's own text and a listing of the directory tell, and gives the
same command with them filled in. A guard uses it only for a second look at a command it would allow: what
it finds can add a refusal, never take one back, so a mistake here cannot let a command through.
Never runs anything, except the read-only `git ls-files`.
"""
from __future__ import annotations

import base64
import binascii
import fnmatch
import glob
import itertools
import os
import re
import shlex
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import shellcmd as SH

BARE, FIXED = "\ue000", "\ue001"  # put before a `$` outside quotes, and before one the shell leaves alone
VARIABLE = re.compile(rf"([{BARE}{FIXED}]?)\$(?:\{{([A-Za-z_]\w*|[0-9@*])(\[[@*0-9]+\])?(?::?-([^{{}}]*))?\}}"
                      r"|([A-Za-z_]\w*|[0-9@*]))")
MAX_VALUES = 64   # spellings tried of one part, at most
MAX_TEXT = 65536  # longer text is not followed
MAX_DEPTH = 4     # functions, scripts and shells within each other
MAX_LISTED = 5000  # directory entries looked at for one listing
FIND_NAMES = ("-name", "-iname", "-path", "-wholename", "-ipath")
FIND_AGES = ("-mtime", "-mmin", "-size")
FIND_NUMBER = re.compile(r"([-+]?)(\d+)([cwbkMG]?)")
FIND_UNITS = {"c": 1, "w": 2, "b": 512, "k": 1 << 10, "M": 1 << 20, "G": 1 << 30}
FIND_NO_TESTS = {"-a", "-and", "-daystart", "-delete", "-depth", "-follow", "-fprint", "-fprint0", "-fprintf", "-ls", "-mount",
                 "-noleaf", "-print", "-print0", "-printf", "-quit", "-regextype", "-true", "-xdev"}
DECLARE = {"export", "declare", "typeset", "local", "readonly"}
PASS_ON = {"cat", "tee", "sort", "uniq", "head", "tail"}  # filters whose output holds their input's lines
# programs that run the rest of their words: name -> options that take a value, words before the command
CARRIERS = {
    "flock": ({"-w", "--timeout", "-E", "--conflict-exit-code"}, 1),
    "setpriv": ({"--reuid", "--regid", "--groups", "--inh-caps", "--ambient-caps", "--bounding-set",
                 "--securebits", "--pdeathsig", "--selinux-label", "--apparmor-profile"}, 0),
    "prlimit": ({"-p", "--pid", "-o", "--output"}, 0), "taskset": ({"-p", "--pid"}, 1), "chrt": ({"-T", "-P", "-D"}, 1),
    "unshare": ({"--propagation", "--setgroups", "-R", "--root", "-w", "--wd", "-S", "--setuid", "-G", "--setgid"}, 0),
    "strace": ({"-e", "-o", "-p", "-s", "-u", "-E", "-a", "-O", "-S", "-P", "-I", "-b", "-X"}, 0),
    "ltrace": ({"-e", "-o", "-p", "-s", "-u", "-a", "-n", "-l", "-x"}, 0),
    "watch": ({"-n", "--interval"}, 0), "script": ({"-c", "--command", "-E", "-I", "-O", "-B", "-T", "-m", "-o"}, 1),
}
# in a one-line program: a call that starts a process, up to its first argument
STARTS = re.compile(r"(?:\b(?:system|popen|Popen|call|check_call|check_output|run|getoutput|getstatusoutput|exec\w*"
                    r"|spawn\w*|posix_spawn|qx|shell_exec|passthru)\b\s*\(?|`)[\s\[(]*")
LITERAL = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"", re.DOTALL)
ONE_LINERS = {"python": "c", "node": "ep", "deno": "", "bun": "ep", "ruby": "e", "perl": "eE", "php": "r"}
NAMES_ONLY = {"-l", "-L", "-c", "-q", "--files-with-matches", "--files-without-match", "--count", "--quiet"}
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "a": "\a", "e": "\x1b"}


class Listed(str):
    """Names that a listing (`ls`, `find`, `git ls-files`) of this directory prints, one per line."""


def plainly(command: str, cwd: Path, matters: Callable[[str], bool], deadline: float) -> list[str]:
    """`command` with what it runs in a roundabout way written out, and what else it runs, each a command
    text; empty when there is nothing to add. `matters`: whether a file name is one the guard looks for;
    a listing gives only those. Raises shellcmd.OutOfTime past `deadline`."""
    if len(command) > MAX_TEXT:
        return []
    reader = _Reader(cwd, matters, deadline)
    text, _ = reader.read(command)
    found = [*([text] if reader.changed else []), *reader.extra]
    # a heredoc given to a shell is a script of its own, with the variables set before it
    if "<<" in command:
        for script in SH.commands(command, deadline)[2]:
            reader.changed, before = False, len(reader.extra)
            text, _ = reader.read(script, 1)
            found += [*([text] if reader.changed else []), *reader.extra[before:]]
    return [text for text in dict.fromkeys(found) if text.strip() and text != command and len(text) <= MAX_TEXT]


def _unescape(text: str) -> str:
    """`text` with the backslash escapes of `printf`, `echo -e` and `$'...'` decoded."""
    def one(match: re.Match) -> str:
        code = match[1]
        if code[0] == "x":
            return chr(int(code[1:], 16))
        return chr(int(code, 8) & 255) if code[0].isdigit() else ESCAPES.get(code, "\\" + code)
    return re.sub(r"\\(x[0-9a-fA-F]{1,2}|[0-7]{1,3}|.)", one, text, flags=re.DOTALL)


def _bare(word: str) -> str:
    return word.replace(BARE, "").replace(FIXED, "")


def _quoted(word: str) -> str:
    """`word` for a command text: quoted, except that its glob characters stay globs."""
    if isinstance(word, SH.Expanded):  # its substitution's output is not known
        return '"$(:)"' + _quoted(str(word))
    word = _bare(word)
    if not re.search(r"[*?\[]", word):
        return shlex.quote(word)
    return "".join(part if part in ("*", "?", "[", "]") else shlex.quote(part)
                   for part in re.split(r"([*?\[\]])", word) if part)


def _text(ran: list[str] | tuple[str]) -> str:
    """The command text of what _Reader.simple says a command runs."""
    return ran[0] if isinstance(ran, tuple) else " ".join(map(_quoted, ran))


def _shell(script: str, *args: str) -> list[str]:
    return ["sh", "-c", script, *args]


def _base64(text: str) -> str | None:
    try:
        return base64.b64decode("".join(text.split()), validate=True).decode()
    except (binascii.Error, ValueError):
        return None


def _printed(words: list[str]) -> str | None:
    """What `echo` or `printf` with these words prints."""
    prog, args = words[0].rsplit("/", 1)[-1], [_bare(w) for w in words[1:]]
    if prog == "echo":
        escapes = False
        while args and re.fullmatch(r"-[neE]+", args[0]):
            escapes = escapes or "e" in args[0]
            args = args[1:]
        text = " ".join(args) + "\n"
        return _unescape(text) if escapes else text
    if args[:1] == ["-v"]:
        return None
    args = args[1:] if args[:1] == ["--"] else args
    if not args:
        return ""
    form, rest, out = args[0], args[1:], []
    spots = len(re.findall(r"%(?!%)", form))
    while True:
        given, rest = iter(rest[:spots]), rest[spots:]
        text = _unescape(form)
        out.append(re.sub(r"%(?:%|[-+ #0-9.]*([a-zA-Z]))", lambda m: "%" if m[1] is None else (
            _unescape(next(given, "")) if m[1] == "b" else next(given, "")), text))
        if not rest or not spots:
            return "".join(out)


def _after_options(words: list[str], valued: set[str], skipped: int = 0) -> list[str]:
    """The command a carrier program runs: its words after its options and `skipped` operands."""
    i = 1
    while i < len(words) and (words[i].startswith("-") or skipped > 0):
        if words[i] == "--":
            i += 1
            break
        if words[i].startswith("-"):
            i += words[i] in valued
        else:
            skipped -= 1
        i += 1
    return words[i + skipped:] if skipped > 0 else words[i:]


def _started(code: str) -> Iterator[list[str]]:
    """The words of each process that the one-line program `code` starts with literal arguments."""
    for match in STARTS.finditer(code):
        words, at = [], match.end()
        if match[0].startswith("`"):
            end = code.find("`", at)
            if end > at:
                yield [code[at:end]]
            continue
        while literal := LITERAL.match(code, at):
            words.append(_unescape(literal[1] if literal[1] is not None else literal[2]))
            at = re.compile(r"\s*,[\s\[(]*").match(code, literal.end())
            at = at.end() if at else len(code)
        if words:
            yield words


class _Reader:
    """One pass over a command, holding what is known of the shell's state on the way."""

    def __init__(self, cwd: Path, matters: Callable[[str], bool], deadline: float):
        self.cwd: Path | None = cwd
        self.matters, self.deadline = matters, deadline
        self.values: dict[str, list[str]] = {}
        self.arrays: dict[str, list[str]] = {}
        self.functions: dict[str, str] = {}
        self.files: dict[str, str] = {}
        self.args: list[str] | None = None  # `$1`, `$2`, ...
        self.zero = "sh"
        self.changed = False
        self.extra: list[str] = []

    # ------------------------------------------------------------ text

    def prepare(self, text: str, depth: int) -> str:
        """`text` without comments and heredocs, with each `$` marked by its quoting, and a substitution
        whose output is known replaced by it."""
        out, i, quote, bodies = [], 0, "", []
        while i < len(text):
            c = text[i]
            if quote == "'":
                quote = "" if c == "'" else quote
                out.append(FIXED + c if c == "$" else c)
            elif c == "\\":
                out.append(FIXED + text[i:i + 2] if text[i + 1:i + 2] == "$" else text[i:i + 2])
                i += 1
            elif c == '"':
                quote = "" if quote else c
                out.append(c)
            elif c == "'" and not quote:
                quote = c
                out.append(c)
            elif text.startswith("$'", i) and not quote:
                end = re.compile(r"(?:[^'\\]|\\.)*").match(text, i + 2, ).end()
                out.append(shlex.quote(_unescape(text[i + 2:end])).replace("$", FIXED + "$"))
                self.changed = self.changed or "\\" in text[i:end] or "-" in text[i:end]
                i = end
            elif text.startswith("$(", i) and not text.startswith("$((", i) or c == "`" or (
                    not quote and text.startswith(("<(", ">("), i)):
                start = i + (1 if c == "`" else 2)
                end = SH.matching_paren(text, start) if c != "`" else text.find("`", start)
                end = len(text) if end < 0 else end
                out.append(self.substituted(text[i:end + 1], text[start:end], quote, depth))
                i = end
            elif c == "$":
                out.append(c if quote else BARE + c)
            elif c == "#" and not quote and (not out or out[-1][-1:] in " \t\n;&|()"):
                end = text.find("\n", i)
                i = (len(text) if end < 0 else end) - 1
            elif not quote and text.startswith("<<<", i):
                out.append("<<<")
                i += 2
            elif not quote and (match := SH.HEREDOC.match(text, i)):
                bodies.append((bool(match[1]), re.sub(r"[\"'\\]", "", match[2])))
                i = match.end() - 1
            elif c == "\n" and bodies and not quote:
                i += 1
                for tabs, delimiter in bodies:
                    while i < len(text):
                        end = text.find("\n", i)
                        end = len(text) if end < 0 else end
                        line, i = text[i:end], end + 1
                        if (line.lstrip("\t") if tabs else line) == delimiter:
                            break
                bodies = []
                out.append("\n")
                continue
            else:
                out.append(c)
            i += 1
        return "".join(out)

    def substituted(self, whole: str, body: str, quote: str, depth: int) -> str:
        """What stands for a substitution: its output when that can be told, else itself."""
        inner = self.branch()
        text, printed = inner.read(body, depth + 1)
        self.extra += [*inner.extra, *([text] if inner.changed else [])]
        if printed is None or isinstance(printed, Listed) and not printed:
            return whole
        self.changed = True
        printed = printed.rstrip("\n")
        if whole.startswith("<("):
            name = f"/dev/fd/known{len(self.files)}"
            self.files[name] = printed
            return name
        if quote:
            return re.sub(r'(["\\`])', r"\\\1", printed).replace("$", FIXED + "\\$")
        return " ".join(word if "*" in word else shlex.quote(word) for word in printed.split()).replace("$", FIXED + "$")

    def branch(self) -> _Reader:
        """A reader for a subshell: it starts with this one's state and leaves it as it was."""
        inner = _Reader(self.cwd, self.matters, self.deadline)
        inner.values, inner.arrays = dict(self.values), dict(self.arrays)
        inner.functions, inner.files = dict(self.functions), self.files
        inner.args, inner.zero = self.args, self.zero
        return inner

    # ------------------------------------------------------------ commands

    def read(self, text: str, depth: int = 0) -> tuple[str, str | None]:
        """(`text` with what is known filled in, what it prints on stdout when all of that is known)."""
        if time.monotonic() > self.deadline:
            raise SH.OutOfTime
        if depth > MAX_DEPTH:
            return _bare(text), None
        tokens, _ = SH._lex(self.prepare(text, depth))
        tokens.append(("o", "\n"))
        out: list[str] = []
        printed: list[list[str | None]] = [[]]  # per open group, what its commands print
        part: list[tuple[str, str]] = []
        piped: str | None = None  # what the pipe in front of this part holds
        doubt, before, i = 0, "", 0
        while i < len(tokens):
            kind, word = tokens[i]
            if (skipped := self.definition(tokens, i)) or (skipped := self.array(tokens, i, part)):
                i, part = skipped, []
                continue
            i += 1
            if kind == "w" or word not in SH.SEPARATORS:
                part.append((kind, word))
                continue
            if part:
                head = next((w for k, w in part if k == "w"), "")
                doubt += (head in ("if", "case", "while", "until")) - (head in ("fi", "esac"))
                if head in ("{", "do", "then"):
                    printed.append([])
                # `;` is no end of a loop's input: each command in it may read the pipe
                body, prints = self.part(part, piped, bool(doubt) or before in ("&&", "||"), depth)
                if head in ("}", "done", "fi") and len(printed) > 1:
                    group = printed.pop()
                    prints = "".join(group) if group and None not in group else None
                out.append(body)
                part = []
            else:
                prints = None if word != ")" else ""
            if word == "(":
                printed.append([])
            elif word == ")" and len(printed) > 1:
                group = printed.pop()
                prints = "".join(group) if group and None not in group else None
            if word in ("|", "|&"):
                piped = prints
            else:
                if word != "(" and out and prints != "":
                    printed[-1].append(prints)
                if word != "(" and not self.reading(tokens, i):
                    piped = None
            out.append(word)
            before = word
        flat = [prints for group in printed for prints in group]
        known = "".join(flat) if flat and None not in flat else None
        return " ".join(out[:-1]).replace("\n ", "\n"), known

    @staticmethod
    def reading(tokens: list, i: int) -> bool:
        """Whether the loop or group that began before `tokens[i]` is still open, so its pipe is too."""
        depth = 0
        for kind, word in tokens[i:i + 400]:
            if kind == "w":
                depth += (word in ("do", "{")) - (word in ("done", "}"))
                if depth < 0 or word == "do":
                    return True
            elif word == "|":
                return False
        return False

    def definition(self, tokens: list, i: int) -> int:
        """Records the function that `tokens[i]` begins to define; the index past it, 0 when there is none."""
        words = [w for _, w in tokens[i:i + 5]]
        if words[:1] == ["function"] and len(words) > 2:
            name, at = words[1], i + 2
        elif words[1:3] == ["(", ")"] and tokens[i][0] == "w":
            name, at = words[0], i + 1
        else:
            return 0
        while at < len(tokens) and tokens[at][1] in ("(", ")", "\n"):
            at += 1
        if at >= len(tokens) or tokens[at] != ("w", "{"):
            return 0
        depth, end = 0, at
        while end < len(tokens):
            depth += (tokens[end] == ("w", "{")) - (tokens[end] == ("w", "}"))
            if depth == 0:
                break
            end += 1
        # kept as marked text: read again, with its arguments, where it is called
        self.functions[name] = " ".join(self.kept(k, w) for k, w in tokens[at + 1:end])
        return end + 1

    @staticmethod
    def kept(kind: str, word: str) -> str:
        """A token as text that lexes to the same word, its variables still quoted or not as they were."""
        if kind == "o":
            return word
        spots = re.split(rf"([{BARE}{FIXED}]?\$)", word)
        out = []
        for spot in spots:
            if spot == BARE + "$":
                out.append("$")
            elif spot == "$":
                out.append('""$')
            elif spot == FIXED + "$":
                out.append("\\$")
            else:
                name = re.match(r"\{[^{}]*\}|\w+|[@*]", spot) if out and out[-1].endswith("$") and out[-1] != "\\$" else None
                rest = spot[name.end():] if name else spot
                if name and out[-1] == '""$':
                    out[-1] = f'"${name[0]}"'
                elif name:
                    out.append(name[0])
                out.append(shlex.quote(rest) if rest and not re.fullmatch(r"[\w@%+=:,./{}*?\[\]-]+", rest) else rest)
        return "".join(out) or "''"

    def array(self, tokens: list, i: int, part: list) -> int:
        """Records the array of `A=(a b)` at `tokens[i]`; the index past it, 0 when there is none."""
        if part or tokens[i][0] != "w" or not re.fullmatch(r"[A-Za-z_]\w*\+?=", tokens[i][1]) or tokens[i + 1:i + 2] != [("o", "(")]:
            return 0
        end = next((j for j in range(i + 2, len(tokens)) if tokens[j] == ("o", ")")), 0)
        name = tokens[i][1].rstrip("+=")
        words = [w for k, w in tokens[i + 2:end] if k == "w"]
        self.arrays[name] = (self.arrays.get(name, []) if "+" in tokens[i][1] else []) + words
        return end + 1 if end else 0

    def spellings(self, words: list[str]) -> list[list[str]]:
        """`words` with the variables that are known filled in, once for each value they may have."""
        names = list(dict.fromkeys(m[2] or m[5] for w in words for m in VARIABLE.finditer(w) if m[1] != FIXED))
        choices = [[(name, value) for value in self.values[name]] for name in names if name in self.values]
        return [self.filled(words, dict(chosen))
                for chosen in itertools.islice(itertools.product(*choices), MAX_VALUES)] or [words]

    def filled(self, words: list[str], values: dict[str, str]) -> list[str]:
        def value(match: re.Match) -> str:
            name = match[2] or match[5]
            if match[1] == FIXED:
                return match[0]
            if match[3] and name in self.arrays:
                return " ".join(self.arrays[name])
            if name in values and not match[3]:
                return values[name]
            if name in ("@", "*") and self.args is not None:
                return " ".join(self.args)
            if name.isdigit() and self.args is not None:
                return self.zero if name == "0" else "".join(self.args[int(name) - 1:int(name)])
            return match[4] if match[4] is not None and name not in values else match[0]

        out = []
        for word in words:
            match = VARIABLE.fullmatch(word)
            name = match and (match[2] or match[5])
            if match and match[1] != FIXED and match[3] in ("[@]", "[*]") and name in self.arrays:
                out += self.arrays[name]
            elif match and name in ("@", "*") and self.args is not None and match[1] != FIXED:
                out += self.args
            elif isinstance(word, SH.Expanded):
                out.append(SH.Expanded(VARIABLE.sub(value, word)))
            else:
                new = VARIABLE.sub(value, word)
                if new != word and match and match[1] == BARE:  # the shell splits what is not quoted
                    out += new.split()
                else:
                    out.append(new)
        return out

    def part(self, part: list[tuple[str, str]], piped: str | None, doubt: bool, depth: int) -> tuple[str, str | None]:
        """(the text of one simple command with what is known filled in, what it prints)."""
        words, redirects, target = [], [], ""
        for kind, word in part:
            if kind == "o":
                target = word
            elif target:
                redirects.append((target, word))
                target = ""
            else:
                words.append(word)
        lead = []
        while words and words[0] in SH.KEYWORDS | {"function"} and words[0] != "coproc":
            lead.append(words.pop(0))
        texts, prints = [], ""
        for number, spelled in enumerate(self.spellings([*words, *(w for _, w in redirects)])):
            count = len(spelled) - len(redirects)
            targets = [(op, w) for (op, _), w in zip(redirects, spelled[count:], strict=True)]
            fed = self.fed(targets, piped)
            now, prints = self.simple(spelled[:count], fed, doubt or number > 0, depth)
            plain = _text(now)
            wrote = [w for op, w in targets if op in SH.OUT_REDIRECTS]
            if wrote:
                if prints is not None:
                    old = self.files.get(_bare(wrote[-1]), "") if ">>" in targets[-1][0] else ""
                    self.files[os.path.normpath(_bare(wrote[-1]))] = old + prints
                prints = ""
            if [_bare(w) for w in spelled] != [_bare(w) for w in [*words, *(w for _, w in redirects)]]:
                self.changed = True
            texts.append(" ".join([plain, *(f"{op} {_quoted(w)}" for op, w in targets if op != "<<<")]).strip())
        texts = [t for t in dict.fromkeys(texts) if t]
        return " ".join([*lead, " ; ".join(texts)]).strip(), prints

    def fed(self, redirects: list[tuple[str, str]], piped: str | None) -> str | None:
        """What stands on a command's stdin, when that is known."""
        for op, word in redirects:
            if op == "<<<":
                piped = _bare(word) + "\n"
            elif op == "<":
                piped = self.files.get(os.path.normpath(_bare(word)))
        return piped

    # ------------------------------------------------------------ one command

    def simple(self, words: list[str], fed: str | None, doubt: bool, depth: int):
        """(what `words` runs, as words or as a 1-tuple of command text; what it prints when known)."""
        env: dict[str, str] = {}
        rest = list(words)
        while rest and SH.ASSIGN.match(rest[0]):
            name, _, value = rest[0].partition("=")
            env[name] = SH.marked(value, rest.pop(0))
        if not rest:
            for name, value in env.items():
                self.assign(name, value, doubt)
            return words, ""
        inner = SH._unwrap(list(rest), {})
        wrappers = rest[:len(rest) - len(inner)]
        names = [w.rsplit("/", 1)[-1] for w in wrappers]
        front = [*words[:len(words) - len(rest)], *wrappers]
        if "env" in names and (split := self.split_string(wrappers)):
            return self.again([*split, *inner], fed, doubt, depth)
        if "xargs" in names:
            return self.xargs(front, wrappers[names.index("xargs"):], inner, fed, doubt, depth)
        if not inner:
            return words, None
        prog = inner[0].rsplit("/", 1)[-1]
        if prog in CARRIERS and (carried := self.carried(prog, inner)):
            return self.again(carried, fed, doubt, depth)
        if prog in self.functions and depth < MAX_DEPTH:
            saved, self.args = self.args, inner[1:]
            text, prints = self.read(self.functions[prog], depth + 1)
            self.args, self.changed = saved, True
            return (text.strip(" ;\n"),), prints
        if prog == "eval":
            text, prints = self.read(" ".join(map(_bare, inner[1:])), depth + 1)
            return [*front, "eval", text], prints
        if shell := SH.shell_argv(SH.Simple(inner)):
            return self.shell(front, shell, fed, depth)
        if prog in ("source", ".") and len(inner) > 1:
            script = fed if inner[1] in SH.STDIN else self.files.get(os.path.normpath(_bare(inner[1])))
            return self.script(words, script, inner[2:] or None, depth)
        if (script := self.files.get(os.path.normpath(_bare(inner[0])))) is not None and "/" in inner[0]:
            return self.script(words, script, inner[1:], depth)
        if prog in ("find", "ls", "git") and (found := self.lists(prog, inner)) is not None:
            return self.found(words, inner, found)
        self.one_liner(prog, inner, depth)
        return words, self.builtin(prog, inner, fed, doubt)

    def again(self, words: list[str], fed: str | None, doubt: bool, depth: int):
        self.changed = True
        return self.simple(words, fed, doubt, depth) if words else (words, None)

    def assign(self, name: str, value: str, doubt: bool) -> None:
        if isinstance(value, SH.Expanded):
            if not doubt:
                self.values.pop(name, None)
            return
        self.values[name] = list(dict.fromkeys([*(self.values.get(name, []) if doubt else []), _bare(value)]))

    @staticmethod
    def split_string(wrappers: list[str]) -> list[str] | None:
        """The words that `env -S '<words>'` runs."""
        for i, word in enumerate(wrappers):
            text = (wrappers[i + 1] if word in ("-S", "--split-string") and i + 1 < len(wrappers) else
                    word[2:] if word.startswith("-S") else
                    word.partition("=")[2] if word.startswith("--split-string=") else "")
            if text:
                try:
                    return shlex.split(_bare(text))
                except ValueError:
                    return None
        return None

    @staticmethod
    def carried(prog: str, words: list[str]) -> list[str]:
        """The command that a program such as `flock` or `strace` runs."""
        for i, word in enumerate(words[1:], start=1):
            if prog in ("flock", "script") and re.fullmatch(r"-[a-zA-Z]*c|--command", word) and i + 1 < len(words):
                return _shell(words[i + 1])
            if word.startswith("--command="):
                return _shell(word.partition("=")[2])
        if prog == "script":
            return []
        command = _after_options(words, *CARRIERS[prog])
        return _shell(" ".join(command)) if prog == "watch" and command else command

    def xargs(self, front: list[str], call: list[str], inner: list[str], fed: str | None, doubt: bool, depth: int):
        """What `xargs` runs with the words it is fed."""
        for i, word in enumerate(call):
            if word in ("-a", "--arg-file"):
                fed = self.files.get(os.path.normpath(_bare(call[i + 1]))) if i + 1 < len(call) else None
        names_only = isinstance(fed, Listed) and set(inner) & NAMES_ONLY
        if not fed or names_only:
            if len(front) and not inner:
                return front, fed
            return [*front, *inner], None
        spot = next((w[2:] or (call[i + 1] if w == "-I" and i + 1 < len(call) else "{}")
                     for i, w in enumerate(call) if w.startswith(("-I", "-i"))), None)
        given = fed.split("\0") if "\0" in fed else fed.splitlines() if spot or isinstance(fed, Listed) else fed.split()
        given = [w.strip("'\"") for w in given if w][:MAX_LISTED]
        if not inner:
            return [*front, *given], " ".join(given) + "\n"
        self.changed = True
        if spot:
            texts = []
            for one in given[:MAX_VALUES]:
                now, _ = self.simple([w.replace(spot, one) for w in inner], None, doubt, depth)
                texts.append(_text(now))
            return (" ; ".join(texts),), None
        now, prints = self.simple([*inner, *given], None, doubt, depth)
        return (now if isinstance(now, tuple) else [*front, *now]), prints

    def shell(self, front: list[str], words: list[str], fed: str | None, depth: int):
        """What `sh ...` runs: its `-c` text, a file this command wrote, or its stdin."""
        operands = [i for i in range(1, len(words)) if not words[i].startswith(("-", "+"))]
        reads_stdin = "-s" in words or not operands or words[operands[0]] in SH.STDIN
        for i, word in enumerate(words[1:-1], start=1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word):
                at = i + 1 + (words[i + 1] == "--" and i + 2 < len(words))
                inner = self.branch()
                inner.zero, inner.args = (words[at + 1] if at + 1 < len(words) else "sh"), words[at + 2:]
                text, prints = inner.read(_bare(words[at]), depth + 1)
                self.extra += inner.extra
                self.changed = self.changed or inner.changed
                return [*front, *words[:at], text if inner.changed else words[at], *words[at + 1:]], prints
        if reads_stdin:
            return self.script([*front, *words], fed, words[operands[0] + 1:] if operands else None, depth)
        name = _bare(words[operands[0]])
        return self.script([*front, *words], self.files.get(os.path.normpath(name)), words[operands[0] + 1:], depth)

    def script(self, words: list[str], script: str | None, args: list[str] | None, depth: int):
        """What running `script` with `args` does, or `words` as they are when it is not known."""
        if script is None:
            return words, None
        inner = self.branch()
        inner.args = args if args is not None else self.args
        text, prints = inner.read(script, depth + 1)
        self.extra += inner.extra
        self.changed = True
        return _shell(text), prints

    def one_liner(self, prog: str, words: list[str], depth: int) -> None:
        """Adds the processes that a one-line program (`python3 -c`, `awk '... system(...)'`) starts."""
        letters = ONE_LINERS.get(re.sub(r"[\d.]+$", "", prog))
        codes = [words[i + 1] for i, w in enumerate(words[:-1]) if letters and re.fullmatch(rf"-\w*[{letters}]|--eval|--print", w)]
        if prog in ("awk", "gawk", "mawk"):
            codes = words[1:]
        for code in codes:
            for started in _started(_bare(code)):
                text = started[0] if len(started) == 1 else shlex.join(started)
                inner = self.branch()
                read, _ = inner.read(text, depth + 1)
                self.extra += [read if inner.changed else text, *inner.extra]

    def builtin(self, prog: str, words: list[str], fed: str | None, doubt: bool) -> str | None:
        """Keeps what a builtin changes in the shell's state; what the command prints when known."""
        if prog in ("echo", "printf"):
            return None if any(isinstance(w, SH.Expanded) for w in words) else _printed(words)
        if prog in DECLARE:
            for word in words[1:]:
                if SH.ASSIGN.match(word):
                    name, _, value = word.partition("=")
                    self.assign(name, SH.marked(value, word), doubt)
            return ""
        if prog == "for" and words[2:3] == ["in"]:
            names = [name for w in words[3:] if not isinstance(w, SH.Expanded) for name in self.matched(_bare(w))]
            self.values[words[1]] = names[:MAX_LISTED] or ["$" + words[1]]
            return ""
        if prog == "set":
            if "--" in words:
                self.args = words[words.index("--") + 1:]
            return ""
        if prog in ("read", "mapfile", "readarray"):
            if fed is not None and len(words) > 1 and not words[-1].startswith("-"):
                lines = fed.splitlines()
                self.values[words[-1]] = lines[:MAX_LISTED] or [""]
                self.arrays[words[-1]] = lines
            return ""
        if prog in ("cd", "pushd"):
            target = _bare(words[1]) if len(words) > 1 else "~"
            known = self.cwd and not isinstance(words[-1], SH.Expanded) and not re.search(r"[$*?\[]", target) and target != "-"
            self.cwd = Path(os.path.normpath(self.cwd / os.path.expanduser(target))) if known else None
            return ""
        if prog in ("test", "[", "[[", "true", "mkdir", "chmod", "touch", "sleep", ":", "export"):
            return ""
        operands = [w for w in words[1:] if not w.startswith("-")]
        if prog == "tee" and fed is not None:
            for name in operands:
                self.files[os.path.normpath(_bare(name))] = fed
            return fed
        if prog == "cat" and operands:
            texts = [self.files.get(os.path.normpath(_bare(name))) for name in operands]
            return "".join(texts) if None not in texts else None
        if prog in ("cp", "mv") and len(operands) == 2 and (text := self.files.get(os.path.normpath(_bare(operands[0])))) is not None:
            self.files[os.path.normpath(_bare(operands[1]))] = text
            return ""
        if fed is None:
            return None
        if prog == "base64" and {"-d", "-D", "--decode"} & set(words):
            return _base64(fed)
        if prog in ("grep", "egrep", "fgrep"):
            return self.grep(words, fed)
        return fed if prog in PASS_ON else None

    def matched(self, word: str) -> list[str]:
        """`word`, and when it is a glob the files it stands for that the guard looks for."""
        if self.cwd is None or not re.search(r"[*?\[]", word):
            return [word]
        found = glob.iglob(os.path.expanduser(word), root_dir=self.cwd)
        return [word, *(name for name in itertools.islice(found, MAX_LISTED) if self.matters(name))]

    @staticmethod
    def grep(words: list[str], fed: str) -> str | None:
        """The lines of `fed` that a `grep` lets through; all of them when its pattern cannot be read."""
        flags = "".join(w[1:] for w in words[1:] if re.fullmatch(r"-[a-zA-Z]+", w))
        patterns = [_bare(w) for w in words[1:] if not w.startswith("-")]
        if len(patterns) != 1 or set(flags) & set("clqofL"):
            return None
        pattern = re.escape(patterns[0]) if "F" in flags or words[0].endswith("fgrep") else patterns[0]
        if "E" not in flags and "P" not in flags and not words[0].endswith("egrep"):
            pattern = re.sub(r"\\?([|+?(){}])", lambda m: m[1] if m[0][0] == "\\" else "\\" + m[1], pattern)
        try:
            wanted = re.compile(pattern, re.IGNORECASE if "i" in flags else 0)
        except re.error:
            return fed
        kept = "".join(line for line in fed.splitlines(True) if bool(wanted.search(line)) != ("v" in flags))
        return Listed(kept) if isinstance(fed, Listed) else kept

    # ------------------------------------------------------------ listings

    def lists(self, prog: str, words: list[str]) -> list[str] | None:
        """The files the guard looks for among those that a listing command names; None for any other
        command, or where the directory is not known."""
        if self.cwd is None or any(isinstance(w, SH.Expanded) for w in words):
            return None
        plain = [_bare(w) for w in words]
        if prog == "find":
            return [name for name in self.find(plain) if self.matters(name)]
        if prog == "ls":
            flags = "".join(w[1:] for w in plain[1:] if re.fullmatch(r"-[a-zA-Z0-9]+", w))
            hidden = set(flags) & set("aAf") or {"--all", "--almost-all"} & set(plain)
            folders = [w for w in plain[1:] if not w.startswith("-")]
            if set(flags) & set("ldRs") or len(folders) > 1:
                return None
            try:
                names = sorted(os.listdir(self.cwd / os.path.expanduser(folders[0]) if folders else self.cwd))
            except OSError:
                return None
            return [n for n in names[:MAX_LISTED] if (hidden or not n.startswith(".")) and self.matters(n)]
        if plain[1:2] == ["ls-files"]:
            return self.git_files(plain[2:])
        if plain[1:2] == ["rm"] and any(re.fullmatch(r"-[a-z]*r[a-z]*", w) for w in plain) and "--cached" not in plain:
            folders = [w for w in plain[2:] if not w.startswith("-")]
            return [n for f in folders if os.path.isdir(self.cwd / f) for n in self.git_files(["--", f]) or []]
        return None

    def git_files(self, args: list[str]) -> list[str] | None:
        try:
            done = subprocess.run(["git", "-c", "core.fsmonitor=false", "ls-files", *args], cwd=self.cwd, capture_output=True,
                                  text=True, timeout=max(min(10, self.deadline - time.monotonic()), 0.1), check=False)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        return [n for n in re.split(r"[\n\0]", done.stdout)[:4 * MAX_LISTED] if n and self.matters(n)]

    def find(self, words: list[str]) -> Iterator[str]:
        """The files a `find` names. A test that is not read here counts as met only beside a name: `find . -perm 600`
        may name any file or none."""
        first = 1
        while first < len(words) and re.fullmatch(r"-(?:[HLPD]|O\d*)", words[first]):
            first += 1 + (words[first] == "-D")
        at = next((i for i in range(first, len(words)) if words[i].startswith(("-", "(", "!"))), len(words))
        tests: list[list[tuple[str, str, bool]]] = [[]]  # met when all of one group are
        pruned: list[list[tuple[str, str, bool]]] = []
        least, depth, no, i = 0, 99, False, at
        while i < len(words):
            word, value = words[i], words[i + 1] if i + 1 < len(words) else ""
            if word in ("!", "-not"):
                no = not no
            elif word in ("-o", "-or"):
                tests.append([])
            elif word in ("-exec", "-execdir", "-ok", "-okdir"):
                while i < len(words) and words[i] not in (";", "+"):
                    i += 1
            elif word in ("-maxdepth", "-mindepth"):
                if value.isdigit():
                    least, depth = (int(value), depth) if word == "-mindepth" else (least, int(value))
                no = False
                i += 1
            elif word == "-prune":
                pruned.append(tests[-1])
            elif word in (*FIND_NAMES, "-type", "-newer") or word in FIND_AGES and FIND_NUMBER.fullmatch(value):
                tests[-1].append((word, value, no))
                no = False
                i += 1
            elif word == "-empty" or word.startswith("-") and word not in FIND_NO_TESTS and not FIND_NUMBER.fullmatch(word):
                tests[-1].append((word, "", no))
                no = False
            i += 1

        def met(group: list, path: str, kind: str) -> bool:
            for test, value, negated in group:
                name = os.path.basename(path)
                if test not in (*FIND_NAMES, "-type"):
                    hit = self.find_state(test, value, path)
                    if hit is None:
                        if any(other in FIND_NAMES for other, *_ in group):
                            continue
                        return False
                    if hit == negated:
                        return False
                    continue
                hit = (value == kind if test == "-type" else fnmatch.fnmatchcase(name.lower(), value.lower())
                       if test == "-iname" else fnmatch.fnmatchcase(name, value) if test == "-name" else
                       fnmatch.fnmatch(path, value))
                if hit == negated:
                    return False
            return True

        seen = 0
        for top in words[first:at] or ["."]:
            todo = [(top, 0)]
            while todo:
                folder, level = todo.pop(0)
                try:
                    entries = sorted(os.scandir(self.cwd / os.path.expanduser(folder)), key=lambda e: e.name)
                except OSError:
                    continue
                for entry in entries:
                    seen += 1
                    if seen > MAX_LISTED or time.monotonic() > self.deadline:
                        return
                    path, kind = os.path.join(folder, entry.name), "d" if entry.is_dir(follow_symlinks=False) else "f"
                    if any(met(group, path, kind) for group in pruned):
                        continue
                    if kind == "d":
                        if level + 1 < depth and entry.name != ".git":
                            todo.append((path, level + 1))
                    elif least <= level + 1 <= depth and any(met(g, path, kind) for g in tests if g not in pruned):
                        yield path

    def find_state(self, test: str, value: str, path: str) -> bool | None:
        """Whether a file's age or size meets a test of `find`; None for a test that is not read here."""
        try:
            info = os.stat(self.cwd / os.path.expanduser(path), follow_symlinks=False)
            if test == "-empty":
                return not info.st_size
            if test == "-newer":
                return info.st_mtime > os.stat(self.cwd / os.path.expanduser(value)).st_mtime
        except OSError:
            return None
        if test not in FIND_AGES:
            return None
        sign, number, unit = FIND_NUMBER.fullmatch(value).groups()
        if test == "-size":
            have = -(-info.st_size // FIND_UNITS[unit or "b"])
        else:
            have = int(time.time() - info.st_mtime) // (86400 if test == "-mtime" else 60)
        return have > int(number) if sign == "+" else have < int(number) if sign == "-" else have == int(number)

    def found(self, words: list[str], inner: list[str], names: list[str]):
        """What a listing command prints, or does to the files it finds."""
        prog, args = inner[0].rsplit("/", 1)[-1], inner[1:]
        if prog == "git" and args[:1] == ["rm"]:
            if not names:
                return words, None
            self.changed = True
            return ["rm", *names], None
        if prog == "find":
            texts = []
            for i, word in enumerate(args):
                if word in ("-exec", "-execdir", "-ok", "-okdir"):
                    end = next((j for j in range(i + 1, len(args)) if args[j] in (";", "+")), len(args))
                    run = args[i + 1:end]
                    takes = any("{}" in w for w in run)
                    if not run or takes and (not names or set(run) & NAMES_ONLY):
                        continue
                    filled = [one for w in run for one in (names if w == "{}" else [w.replace("{}", names[0]) if takes else w])]
                    now, _ = self.simple(filled, None, False, MAX_DEPTH - 1)
                    texts.append(_text(now))
                elif word == "-delete" and names:
                    texts.append(shlex.join(["rm", *names]))
            if texts:
                self.changed = True
                self.extra += texts
                return words, None
        joined = "\0" if prog == "find" and "-print0" in args or prog == "git" and "-z" in args else "\n"
        return words, Listed("".join(name + joined for name in names))
