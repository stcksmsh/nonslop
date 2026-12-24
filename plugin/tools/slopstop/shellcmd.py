"""Read a shell command line the way a guard needs to: which programs run, with which arguments.

Stdlib only. Not a shell: it never expands variables or globs and never runs anything. It splits a
command into simple commands, sets heredoc bodies apart, drops comments, keeps quoted text as one argument
(so a flag-shaped word inside a commit message is an argument value, not a flag), looks inside
`$(...)`, backticks, `bash -c '...'` and `eval`, and strips runner prefixes (`env`, `sudo`,
`timeout`, ...). `commands` also reads what a package runner (`npx`, `uv run`) and a heredoc fed to a
shell run; both hooks call it. What it cannot see (variables, globs, a program such as `ssh` or
`find -exec` that runs its arguments) stays unseen; the Stop-time diff check is the authority for those.
"""
from __future__ import annotations

import fnmatch
import itertools
import os
import re
import shlex
import time
from dataclasses import dataclass, field

MAX_DEPTH = 3
SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")", "\n"}
OUT_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
BUSYBOX_SHELLS = {"sh", "ash", "hush"}  # `busybox sh ...` runs a shell
STDIN = {"/dev/stdin", "/dev/fd/0", "-"}
# runner prefixes: name -> options that take a value
WRAPPERS = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-U"}, "env": {"-u", "-C", "-S"}, "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"}, "timeout": {"-s", "-k"}, "nohup": set(), "time": set(),
    "command": set(), "exec": {"-a"}, "builtin": set(), "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"}, "setsid": set(), "chronic": set(),
}
# the shell's own words that a command may stand behind: `then git ...`, `{ rm x; }`
KEYWORDS = {"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "esac", "{", "}", "!", "coproc",
            "time"}
# and those followed by words of their own, not by a command
HEADS = {"for", "select", "case", "function"}
# package-manager runners: (program, subcommand) -> their options that take a value
RUNNERS = {
    ("uv", "run"): {"--with", "-w", "--with-editable", "--with-requirements", "--python", "-p", "--project",
                    "--directory", "--package", "--extra", "--group", "--only-group", "--env-file", "--index",
                    "--index-url", "-i", "--extra-index-url", "--default-index"},
    ("npx", ""): {"-p", "--package", "-w", "--workspace"},
    ("npm", "exec"): {"-p", "--package", "-w", "--workspace"},
    ("pnpm", "exec"): {"--filter", "-F", "--dir", "-C"},
    ("pnpm", "dlx"): {"--package", "--dir", "-C"},
    ("yarn", "exec"): set(),
}
# runner options known to take no value; any other option may take one, and both readings are judged
RUNNER_FLAGS = {"-y", "--yes", "--no", "-q", "--quiet", "-v", "--verbose", "--frozen", "--locked", "--no-sync",
                "--isolated", "--all-extras", "--no-dev", "--offline", "--active", "--no-project", "--exact",
                "--recursive", "-r", "--parallel", "--silent", "-s"}
# runner options that make the rest a shell script: `npx -c '<script>'`, `pnpm exec --shell-mode ...`
RUNNER_SHELL = {"-c", "--call", "--shell-mode"}
RUNNER_UNKNOWN = 16  # options of one runner call read both ways, at most
HEREDOC = re.compile(r"""(?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|"[^"\n]*"|[^\s<>|;&()'"])*)""")
# a delimiter whose quoting shlex removes as the shell does; any other is not trusted to end its body
DELIMITER = re.compile(r"""(?:'[^']*'|"[^"\\$`]*"|\\[^\n]|[\w.@%+=:,/-])+""")
MARK = "NONSLOP\x00MARK"  # a word no command holds, to see where the parser stands after a prefix
MAX_NESTING = 8  # substitutions open around a `<<`, at most


class OutOfTime(Exception):
    """The time budget ran out before the command was fully read, or it nests too deeply to read."""


class Expanded(str):
    """A word that held a substitution, whose output is not in it: `$(pwd)/x` reads `/x`."""


def marked(text: str, *sources: str) -> str:
    """`text`, Expanded when a word it was made from is."""
    return Expanded(text) if any(isinstance(s, Expanded) for s in sources) else text


@dataclass
class Simple:
    """One simple command: `A=1 prog arg ... > out`."""
    argv: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    writes: list[str] = field(default_factory=list)   # targets of output redirections
    reads: list[str] = field(default_factory=list)    # targets of input redirections
    heredocs: list[str] = field(default_factory=list, repr=False)  # bodies of `<<` fed to its stdin
    prefix: list[str] = field(default_factory=list, repr=False)  # the keywords and wrappers taken off argv

    @property
    def prog(self) -> str:
        return self.argv[0].rsplit("/", 1)[-1] if self.argv else ""


def matching_paren(text: str, start: int) -> int:
    """Where the `)` stands that closes the `(` before `start`, else the end of `text`."""
    depth, j, quote = 1, start, ""
    while j < len(text):
        c = text[j]
        if quote:
            if c == "\\" and quote == '"':
                j += 1
            elif c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c == "\\":
            j += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return len(text)


def _lex(text: str, bodies: list[tuple[int, str]] | None = None) -> tuple[list[tuple[str, str]], list[str]]:
    """Tokens as (kind, text) with kind 'w' (word) or 'o' (operator), plus the bodies of command
    substitutions found on the way. Each heredoc body goes to `bodies`, when given, with the index of
    the token after its `<<`. Never raises: an unterminated quote runs to the end."""
    tokens: list[tuple[str, str]] = []
    subs: list[str] = []
    word: list[str] = []
    in_word = False
    outside = expanded = isinstance(text, Expanded)
    heredocs: list[tuple[str, bool, int]] = []
    i, n = 0, len(text)

    def flush() -> None:
        nonlocal in_word, expanded
        if in_word:
            tokens.append(("w", Expanded("".join(word)) if expanded else "".join(word)))
            word.clear()
            in_word, expanded = False, outside

    def substitution(j: int) -> int:
        """`text[j]` is the `(` of `$(`; record the body, return the index after the `)`."""
        nonlocal expanded
        expanded = True
        end = matching_paren(text, j + 1)
        subs.append(text[j + 1:end])
        return end + 1

    while i < n:
        c = text[i]
        if c == "\n":
            flush()
            tokens.append(("o", "\n"))
            i += 1
            for delimiter, strip_tabs, at in heredocs:  # the bodies start on the next line
                lines = []
                while i < n:
                    end = text.find("\n", i)
                    end = n if end < 0 else end
                    line = text[i:end]
                    i = min(end + 1, n)
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
                    lines.append(line)
                if bodies is not None:
                    bodies.append((at, "\n".join(lines)))
            heredocs.clear()
            continue
        if c in " \t":
            flush()
            i += 1
            continue
        if c == "#" and not in_word:
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            word.append(text[i + 1:i + 2])
            in_word = True
            i += 2
            continue
        if c == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            word.append(text[i + 1:end])
            in_word = True
            i = end + 1
            continue
        if c == '"':
            in_word = True
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    word.append(text[i + 1])
                    i += 2
                elif text.startswith("$(", i):
                    i = substitution(i + 1)
                elif text[i] == "`":
                    end = text.find("`", i + 1)
                    end = n if end < 0 else end
                    subs.append(text[i + 1:end])
                    expanded = True
                    i = end + 1
                else:
                    word.append(text[i])
                    i += 1
            i += 1
            continue
        if text.startswith("$(", i):
            in_word = True
            i = substitution(i + 1)
            continue
        if c == "`":
            end = text.find("`", i + 1)
            end = n if end < 0 else end
            subs.append(text[i + 1:end])
            in_word = expanded = True
            i = end + 1
            continue
        if text.startswith(("<(", ">("), i):
            in_word = True
            i = substitution(i + 1)
            continue
        if text.startswith("<<", i) and not text.startswith("<<<", i):
            flush()
            i += 2
            strip_tabs = text.startswith("-", i)
            i += strip_tabs
            match = re.match(r"[ \t]*(['\"]?)([^\s'\"<>|;&()]+)\1", text[i:])
            if match:
                heredocs.append((match[2].lstrip("\\"), strip_tabs, len(tokens)))
                i += match.end()
            continue
        matched = next((op for op in ("&>>", "<<<", "&&", "||", "|&", "&>", ">>", ">|", ">&", "<&",
                                      ";", "|", "&", "(", ")", ">", "<") if text.startswith(op, i)), None)
        if matched:
            if matched in (">", ">>", ">|", ">&", "<", "<&") and in_word and "".join(word).isdigit():
                word.clear()  # the fd number of `2>file`
                in_word = False
            flush()
            tokens.append(("o", matched))
            i += len(matched)
            continue
        word.append(c)
        in_word = True
        i += 1
    flush()
    return tokens, subs


def _unwrap(argv: list[str], env: dict[str, str]) -> list[str]:
    """Drop runner prefixes so argv[0] is the program that does the work."""
    while argv:
        name = argv[0].rsplit("/", 1)[-1]
        if name not in WRAPPERS:
            return argv
        takes_value = WRAPPERS[name]
        i = 1
        while i < len(argv):
            arg = argv[i]
            if name == "env" and ASSIGN.match(arg):
                key, _, value = arg.partition("=")
                env[key] = value
            elif arg.startswith("-") and arg != "-":
                if arg in takes_value:
                    i += 1
            elif name == "timeout" and re.fullmatch(r"[\d.]+[smhd]?", arg):
                pass
            else:
                break
            i += 1
        argv = argv[i:]
    return argv


def _past_keywords(argv: list[str], env: dict[str, str]) -> list[str]:
    """`_unwrap` that also drops the shell keywords in front of a command, and what may follow them."""
    while argv := _unwrap(argv, env):
        if argv[0] == "function" or argv[0] == "coproc" and argv[2:3] == ["{"]:
            argv = argv[2:]  # `function name {`, `coproc name {`
        elif ASSIGN.match(argv[0]):
            key, _, value = argv[0].partition("=")
            env[key] = marked(value, argv[0])
            argv = argv[1:]
        elif argv[0] in KEYWORDS:
            argv = argv[1:]
        else:
            break
    return argv


def parse(command: str, _depth: int = 0, keywords: bool = False) -> list[Simple]:
    """Every simple command in `command`, including those in substitutions and `sh -c` bodies, after
    those around them. `keywords` reads each command from behind the shell keywords in front of it.
    Raises OutOfTime for a script nested too deeply, rather than leave it unread."""
    if not isinstance(command, str):
        return []
    if _depth > 2 * MAX_DEPTH:
        raise OutOfTime
    bodies: list[tuple[int, str]] = []
    tokens, subs = _lex(command, bodies)
    fed = {}  # token index -> heredoc bodies given to the command that token is in
    for at, body in bodies:
        fed.setdefault(at, []).append(body)
    out: list[Simple] = []
    current = Simple()
    pending = ""  # a redirection operator waiting for its target

    def close() -> None:
        nonlocal current
        if current.argv or current.env or current.writes or current.reads or current.heredocs:
            out.append(_unwrapped(current, keywords))
        current = Simple()

    for index, (kind, text) in enumerate(tokens):
        current.heredocs += fed.pop(index, [])
        if kind == "o":
            if text in SEPARATORS:
                close()
                pending = ""
            else:
                pending = text
            continue
        if pending:
            if pending in OUT_REDIRECTS:
                current.writes.append(text)
            elif pending in ("<", "<<<"):
                if pending == "<":
                    current.reads.append(text)
            pending = ""
            continue
        if not current.argv and ASSIGN.match(text):
            key, _, value = text.partition("=")
            current.env[key] = marked(value, text)
            continue
        current.argv.append(text)
    current.heredocs += [body for at in sorted(fed) for body in fed[at]]  # a `<<` at the very end
    close()
    inner = [body for simple in out if (body := shell_body(simple)) is not None]
    for body in inner + [marked(sub, command) for sub in subs]:
        out.extend(parse(body, _depth + 1, keywords))
    return out


def _unwrapped(simple: Simple, keywords: bool) -> Simple:
    words = simple.argv
    simple.argv = (_past_keywords if keywords else _unwrap)(words, simple.env)
    simple.prefix = words[:len(words) - len(simple.argv)]
    return simple


def shell_argv(simple: Simple) -> list[str] | None:
    """The argv of a shell call (`bash ...`, `fish ...`, also `busybox sh ...`), None for any other."""
    if simple.prog == "busybox" and simple.argv[1:2] and simple.argv[1] in BUSYBOX_SHELLS:
        return simple.argv[1:]
    return simple.argv if simple.prog in SHELLS else None


def runs_stdin(simple: Simple) -> bool:
    """Whether the shell runs what this command reads on stdin as a script: a shell, `eval` (of a
    substitution that may print it), or `source`/`.` of stdin."""
    if simple.prog in ("source", "."):
        return len(simple.argv) < 2 or simple.argv[1] in STDIN
    return simple.prog == "eval" or shell_argv(simple) is not None


def shell_body(simple: Simple) -> str | None:
    """The script of `bash -c '<script>'` or `eval <script>`."""
    if simple.prog == "eval":
        return marked(" ".join(simple.argv[1:]), *simple.argv)
    if (argv := shell_argv(simple)) is not None:
        for i, arg in enumerate(argv[1:-1], start=1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg):
                script = i + 1
                if argv[script] == "--" and script + 1 < len(argv):
                    script += 1
                return argv[script]
    return None


def heredoc_operator(prefix: str) -> bool:
    """Whether the shell reads a `<<` right after `prefix` as an operator: by the same quoting,
    comment and heredoc-body rules as the command parser, also inside a substitution. Past
    MAX_NESTING open substitutions the command is not read (OutOfTime)."""
    for _ in range(MAX_NESTING):
        tokens, subs = _lex(prefix + " " + MARK)
        if tokens and tokens[-1] == ("w", MARK):
            return True
        if not (subs and subs[-1].endswith(" " + MARK)):
            return False
        prefix = subs[-1][:-len(MARK) - 1]
    raise OutOfTime


def heredocs(command: str, deadline: float) -> list[tuple[str, bool]]:
    """(body, quoted delimiter) of each heredoc in `command`. A body whose delimiter cannot be told,
    or that the command parser would end elsewhere, runs to the end: reading too much only adds checks."""
    lines, out, i, offset = command.split("\n"), [], 0, 0
    while i < len(lines):
        line, start = lines[i], offset
        offset += len(line) + 1
        i += 1
        for match in HEREDOC.finditer(line):
            if time.monotonic() > deadline:
                raise OutOfTime
            if not heredoc_operator(command[:start + match.start()]):
                continue
            dash, word = match.groups()
            delimiter = shlex.split(word)[0] if DELIMITER.fullmatch(word) else None
            parsed = re.fullmatch(r"(['\"]?)([^\s'\"<>|;&()]+)\1", word)
            if parsed is None or parsed[2].lstrip("\\") != delimiter:
                delimiter = None
            body = []
            while i < len(lines) and (lines[i].lstrip("\t") if dash else lines[i]) != delimiter:
                body.append(lines[i])
                offset += len(lines[i]) + 1
                i += 1
            offset += len(lines[i]) + 1 if i < len(lines) else 0
            i += 1
            out.append(("\n".join(body), delimiter is not None and word != delimiter))
    return out


def substitutions(body: str, deadline: float) -> list[str]:
    """The `$(...)` and backtick commands the shell runs in an unquoted heredoc body. Quotes around
    them are text, so each one is read from where it starts; a backtick may open or close one."""
    found = []
    for i in range(len(body)):
        if body.startswith("$(", i):
            if time.monotonic() > deadline:
                raise OutOfTime
            found.append(body[i + 2:matching_paren(body, i + 2)])
    ticks = [i for i, c in enumerate(body) if c == "`"]
    return found + [body[a + 1:b] for a, b in itertools.pairwise(ticks)]


def option_ends(args: list[str], values: set[str]) -> set[int]:
    """Where the wrapped command may start in a runner's arguments. An option not known to take no
    value may take one, so both readings are kept. Past RUNNER_UNKNOWN such options the call is not
    read at all (OutOfTime): the readings multiply through nested runners."""
    todo, seen, found, unknown = [0], set(), set(), 0
    while todo:
        i = todo.pop()
        if i in seen or i >= len(args):
            continue
        seen.add(i)
        arg = args[i]
        if arg == "--":
            found.add(i + 1)
        elif not arg.startswith("-") or arg == "-":
            found.add(i)
        elif arg in values:
            todo.append(i + 2)
        elif arg in RUNNER_FLAGS or arg.startswith("--") and "=" in arg:
            todo.append(i + 1)
        else:
            unknown += 1
            if unknown > RUNNER_UNKNOWN:
                raise OutOfTime
            todo += [i + 1, i + 2]
    return {i for i in found if i < len(args)}


def runner_reads(simple: Simple) -> list[list[str]]:
    """The commands a package-manager runner (`uv run`, `npx`, `pnpm exec`, ...) may run, each as the
    argv it would have if run directly."""
    argv, reads = simple.argv, []
    for (prog, sub), values in RUNNERS.items():
        if simple.prog != prog:
            continue
        # the runner's own options before `sub` are not known, so `sub` may be any word equal to it
        starts = [j + 1 for j in range(1, len(argv)) if argv[j] == sub] if sub else [1]
        for args in (argv[j:] for j in starts):
            reads += [args[i:] for i in sorted(option_ends(args, values))]
            reads += [["sh", "-c", marked(" ".join(args[k + 1:]), *args)] for k, a in enumerate(args) if a in RUNNER_SHELL]
            reads += [["sh", "-c", marked(a.partition("=")[2], a)] for a in args if a.startswith("--call=")]
    return reads


def with_runners(simples: list[Simple], deadline: float, seen: dict | None = None, depth: int = 0) -> list[Simple]:
    """`simples` plus, for each runner among them, the commands it runs (also inside `sh -c` bodies),
    carrying the runner's environment and redirections. A command already read at this depth or
    above is not read again: the readings of nested runners overlap, and reading each anew grows
    exponentially. One not read yet past MAX_DEPTH runners raises OutOfTime."""
    seen = {} if seen is None else seen
    out = []
    for simple in simples:
        out.append(simple)
        for argv in runner_reads(simple):
            if time.monotonic() > deadline:
                raise OutOfTime
            key = (tuple(argv), tuple(map(type, argv)), tuple(simple.writes), tuple(simple.reads),
                   tuple(sorted(simple.env.items())))
            if seen.get(key, depth + 1) <= depth:
                continue
            if depth >= MAX_DEPTH:
                raise OutOfTime
            seen[key] = depth
            read = _unwrapped(Simple(argv, dict(simple.env), list(simple.writes), list(simple.reads)), True)
            body = shell_body(read)
            inner = [read] + (parse(body, 1, True) if body is not None else [])
            out += with_runners(inner, deadline, seen, depth + 1)
    return out


def waits_for_script(simple: Simple) -> bool:
    """Whether a shell call (see runs_stdin) may run text that its words do not name: from a pipe, a
    substitution, a variable, a glob or xargs. Not `bash t.sh`, nor `bash <<E`, whose text is its own."""
    words = (shell_argv(simple) or simple.argv)[1:]
    if any(isinstance(w, Expanded) or re.search(r"[$`*?\[{]", w) for w in [*words, *simple.reads]):
        return shell_body(simple) is None or any(isinstance(w, Expanded) or re.search(r"[$`]", w) for w in words)
    if "xargs" in (w.rsplit("/", 1)[-1] for w in simple.prefix):
        return True
    named = shell_body(simple) is not None or any(
        not w.startswith(("-", "+", "/dev/", "/proc/")) for w in words) and not {"-s", "-"} & set(words)
    return not (named or simple.reads or simple.heredocs)


def used_again(target: str, writer: Simple, simples: list[Simple], deadline: float) -> bool:
    """Whether a file that `writer` writes may be used by another command: its name stands in one of
    their words, sources or heredocs, or a glob, a variable, a substitution, xargs or its directory may
    give it. Only a plain literal `target` can be told."""
    if isinstance(target, Expanded) or re.search(r"[$`*?\[{]", target) or target.startswith(("/dev/", "/proc/")):
        return target != "/dev/null"
    path = os.path.normpath(target)
    name = os.path.basename(path)
    for other in simples:
        if time.monotonic() > deadline:
            raise OutOfTime
        if other is writer:
            continue
        if any(name in text for text in [*other.argv, *other.reads, *other.env.values(), *other.heredocs]):
            return True
        if any(w.rsplit("/", 1)[-1] == "xargs" for w in other.prefix):
            return True
        if other.prog in ("cd", "pushd", "mkdir", "echo", "printf"):
            continue
        for word in [*other.argv, *other.reads]:
            if (isinstance(word, Expanded) or re.search(r"[$`{]", word) or word in (".", "./", "..", "/")
                    or path.startswith(os.path.normpath(word or "-") + "/")
                    or any(fnmatch.fnmatchcase(name, part) for part in re.split(r"[\s/=:,'\"]+", word)
                           if re.search(r"[*?\[]", part))):
                return True
    return False


def scripts_fed(docs: list[tuple[str, bool]], simples: list[Simple], deadline: float) -> list[str]:
    """The heredoc bodies of `docs` that a shell among `simples` runs, or may run. A body is only text
    when no shell waits for a script from elsewhere, the command it is given to is known and names no
    shell, and no file that command names is used again."""
    shells = [simple for simple in simples if runs_stdin(simple)]
    if not shells:
        return []
    if any(map(waits_for_script, shells)):
        return [body for body, _ in docs]
    given: dict[str, list[Simple]] = {}
    for simple in simples:
        for body in simple.heredocs:
            given.setdefault(body, []).append(simple)

    def text(simple: Simple) -> bool:
        return (bool(simple.prog) and not runs_stdin(simple)
                and not any(w.rsplit("/", 1)[-1] in SHELLS for w in [*simple.argv, *simple.prefix])
                and not any(used_again(target, simple, simples, deadline) for target in
                            [*simple.writes, *(w for w in simple.argv[1:] if not w.startswith("-"))]))

    return [body for body, _ in docs if not (body in given and all(map(text, given[body])))]


def commands(command: str, deadline: float, depth: int = 0) -> tuple[list[Simple], list[tuple[str, bool]], list[str]]:
    """What a shell runs for `command`, as one reader for every hook: every simple command, each from
    behind the shell keywords and runners in front of it; the heredocs (body, quoted delimiter); and the
    scripts run from those, already read into the commands: the substitutions of an unquoted body, and
    all of a body fed to a shell, `source` or `eval` (see scripts_fed). Raises OutOfTime past
    `deadline`, or for a script nested deeper than MAX_DEPTH, rather than leave some of it unread."""
    if time.monotonic() > deadline:
        raise OutOfTime
    simples = with_runners(parse(command, keywords=True), deadline)
    docs = heredocs(command, deadline)
    scripts = [sub for body, quoted in docs if not quoted for sub in substitutions(body, deadline)]
    scripts += scripts_fed(docs, simples, deadline)
    if scripts and depth >= MAX_DEPTH:
        raise OutOfTime
    for script in list(scripts):
        for found, more in zip((simples, docs, scripts), commands(script, deadline, depth + 1), strict=True):
            found += more
    return simples, docs, scripts


# ---------------------------------------------------------------- git

GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix",
                    "--config-env", "--list-cmds", "--attr-source"}


@dataclass
class Git:
    sub: str
    args: list[str]             # everything after the subcommand
    config: list[str]           # `-c key=value` overrides, lowercased keys
    directory: str | None = None


def git_call(cmd: Simple) -> Git | None:
    """The git subcommand of a simple command, skipping git's own global options."""
    if cmd.prog != "git":
        return None
    argv, config, directory, i = cmd.argv, [], None, 1
    while i < len(argv):
        arg = argv[i]
        if arg in GIT_GLOBAL_VALUE and i + 1 < len(argv):
            if arg == "-c":
                config.append(argv[i + 1])
            elif arg == "-C" and argv[i + 1]:
                # git changes into each -C in turn: a relative one is taken from the one before
                directory = os.path.join(directory, argv[i + 1]) if directory else argv[i + 1]
            i += 2
        elif arg.startswith("-c") and "=" in arg and not arg.startswith("--"):
            config.append(arg[2:])
            i += 1
        elif arg.startswith("-"):
            i += 1
        else:
            keys = [c.partition("=")[0].lower() + "=" + c.partition("=")[2] for c in config]
            return Git(arg, argv[i + 1:], keys, directory)
    return None


def options(args: list[str], short_value: str = "", long_value: tuple[str, ...] = ()) -> tuple[set[str], list[str], list[str]]:
    """Split arguments into (short flag letters, long options without values, positionals).

    `short_value` lists the short options that take a value (`-m msg`, `-mmsg`); `long_value` the long
    ones (`--message msg`). Their values are skipped, so a value that looks like a flag is not one.
    Everything after `--` is positional.
    """
    shorts: set[str] = set()
    longs: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            positional.extend(args[i + 1:])
            break
        if arg.startswith("--"):
            name = arg.partition("=")[0]
            longs.append(name)
            if "=" not in arg and any(full.startswith(name) for full in long_value):
                i += 1
        elif arg.startswith("-") and len(arg) > 1:
            for j, letter in enumerate(arg[1:], start=1):
                if letter in short_value:
                    if j == len(arg) - 1:
                        i += 1  # the value is the next argument
                    break
                shorts.add(letter)
        else:
            positional.append(arg)
        i += 1
    return shorts, longs, positional


def has_long(longs: list[str], full: str, minimum: int) -> bool:
    """True when one of `longs` is `full` or an abbreviation of it git would accept."""
    return any(full.startswith(name) and len(name) >= minimum for name in longs)
