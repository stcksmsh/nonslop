"""Reads a request or specification: its runnable examples, the files they need, and its rules and edge cases.

Deterministic and forgiving: it finds what is written in the usual ways (`$ command` blocks, curl, HTTP, doctest,
tables, "`command` prints `text`") and lists every other rule in words, for a check that somebody adds.
"""
import doctest
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

SHELL = {"sh", "bash", "shell", "console", "zsh", "shell-session", "terminal", "sh-session", "shellsession"}
OUTPUT = {"", "text", "txt", "output", "json", "csv", "plain", "plaintext", "yaml", "xml", "html", "console", "tsv",
          "http", "markdown", "md"}
SOURCE = re.compile(r"\.(?:py|js|mjs|ts|tsx|jsx|go|rs|java|rb|php|c|h|cc|cpp|cs|kt|swift|sh)$")
METHOD = r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
REQUEST_LINE = re.compile(rf"({METHOD}) (?:https?://[^/\s]+)?(/\S*)(?: HTTP/[\d.]+)?")
STATUS_LINE = re.compile(r"(?:HTTP/[\d.]+ |status:? |<-? ?)?([1-5]\d\d)(?: [A-Z][\w' -]*)?", re.IGNORECASE)
EXIT_NOTE = re.compile(r"[(\[#\s]*exit(?:s|ed)?(?: with)?(?: code| status)?[:=]? ?(\d+)[)\]]?", re.IGNORECASE)
PLACEHOLDER = re.compile(r"<[A-Za-z][\w -]*>|\[[A-Za-z-][^\]]*\]|\.\.\.|…")
FILE_NAME = r"[\w./-]*\w\.[A-Za-z]\w{0,7}"
CAPTION = re.compile(rf"(?:`({FILE_NAME})`|\*\*({FILE_NAME})\*\*|\bfile:? ({FILE_NAME})\b|^\W*({FILE_NAME})\W*$)",
                     re.IGNORECASE)
WRITTEN = re.compile(r"\b(?:writes?|written|creates?|produces?|generates?|saves?|becomes?|contains?|output|results?|"
                     r"expected|after|afterwards)\b", re.IGNORECASE)
GIVES = re.compile(r"`([^`]+)`\s*(?:should |must |will |then )?(?:prints?|outputs?|returns?|gives?|shows?|displays?|"
                   r"->|→|=>|results? in)\s*(?:exactly |just |the text )?`([^`]*)`")
ANSWERS = re.compile(rf"`({METHOD}) (/[^\s`]*)`[^.`;]*?\b(?:returns?|responds?|gives?|answers?)\b(?:(?!\bor\b)[^.`;])*?"
                     r"`?\b([1-5]\d\d)\b`?(?! (?:if|when|for|unless|on)\b)")
# What stands for a value in prose: `/items/ID`, `/items/{id}`, `/items/:id`, `todo.py done N`.
STANDS_FOR = re.compile(r"[{<]|/:|(?:^|[/= ])(?:[A-Z][A-Z_]+|[NXYK])(?=$|[/&? ])")
RULE = re.compile(r"\b(?:must|should|shall|never|always|only|cannot|can't|don't|doesn't|not|no longer|at least|at most|"
                  r"exactly|by default|defaults? to|if|when|unless|instead|exit(?:s)?|errors?|required|optional|adds?|prints?|"
                  r"shows?|lists?|returns?|writes?|reads?|deletes?|removes?|marks?|sorts?|accepts?|supports?|creates?|"
                  r"updates?|saves?|stores?|counts?|keeps?|gives?|respon\w+|sorted|ignored|rejected)\b"
                  r"|^(?:please |also |then |now |and )*(?:make|change|rename|let|allow|use|ensure|handle|reject|build|implement|"
                  r"treat|ignore|round|format|include|replace|drop|fix|extend)\b", re.IGNORECASE)
EDGE = re.compile(r"\b(?:empty|missing|invalid|errors?|unknown|duplicates?|negative|zero|not found|no such|fails?|"
                  r"failure|exit (?:code|status)|reject\w*|malformed|too (?:long|large|many|few)|without|already|"
                  r"overflow|unless|except|non-\w+|blank|whitespace|stderr)\b", re.IGNORECASE)
# Not the behaviour of a program: they install, act on other machines or wait for a person. This only keeps them out of
# the record; whether anything may run is the user's answer or the sandbox's matter, never this list's.
OTHER = set("""sudo su doas ssh scp sftp rsync docker docker-compose podman kubectl helm terraform aws gcloud az pip pip3
pipx npm npx yarn pnpm apt apt-get yum dnf pacman brew snap choco winget systemctl service launchctl shutdown reboot
kill killall pkill crontab at vim vi nano emacs less more top htop open xdg-open code gh git wget dd mkfs mount umount
passwd chown useradd claude""".split())
SETUP = set("""cat echo printf ls mkdir cp mv rm touch head tail grep sed awk sort uniq wc cut tr diff cmp chmod test [
true false seq jq xxd od tee find ln pwd env date sleep basename dirname stat file which""".split())
RUNNERS = {"python": 0, "python3": 0, "node": 0, "ruby": 0, "bash": 0, "sh": 0, "perl": 0, "php": 0}


@dataclass
class Example:
    step: list[dict]
    line: int
    text: str
    files: dict[str, str] = field(default_factory=dict)
    shown_files: dict[str, str] = field(default_factory=dict)


@dataclass
class Request:
    examples: list[Example] = field(default_factory=list)
    rules: list[tuple[str, str, int]] = field(default_factory=list)  # kind, text, line
    left_out: list[str] = field(default_factory=list)


@dataclass
class Block:
    fence: bool
    line: int
    lines: list[str]
    info: str = ""


def blocks(text: str) -> list[Block]:
    """Fenced code, `$ ` transcripts outside a fence, and the paragraphs between them."""
    found: list[Block] = []
    fence = ""
    for number, line in enumerate(text.expandtabs(4).split("\n"), 1):
        mark = re.match(r"\s*(`{3,}|~{3,})\s*(.*)$", line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2]:
                fence = ""
            else:
                found[-1].lines.append(line)
        elif mark:
            fence = mark[1]
            found.append(Block(True, number + 1, [], mark[2].strip().strip("{}. ")))
        elif re.match(r"\s*(?:\$|>>>) \S", line) and not (found and found[-1].info == "bare" and found[-1].lines):
            found.append(Block(True, number, [line], "bare"))
        elif not line.strip():
            found.append(Block(False, number, []))
        elif found and found[-1].lines and (not found[-1].fence or found[-1].info == "bare"):
            found[-1].lines.append(line)
        else:
            found.append(Block(False, number, [line]))
    for block in found:
        if block.fence:
            block.lines = dedent(block.lines)
    return [block for block in found if block.lines]


def dedent(lines: list[str]) -> list[str]:
    room = min((len(line) - len(line.lstrip()) for line in lines if line.strip()), default=0)
    return [line[room:] for line in lines]


def segments(command: str) -> list[list[str]] | None:
    """The words of each command of a shell line, None when they cannot be told."""
    try:
        lexer = shlex.shlex(command.split("\n")[0], posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return None
    parts: list[list[str]] = [[]]
    for word in words:
        if word and set(word) <= set("|&;()"):
            parts.append([])
        else:
            parts[-1].append(word)
    return [part for part in parts if part]


def kind_of(command: str) -> str:
    """`program`, `setup` for ordinary tools only, or why the line is left out."""
    if PLACEHOLDER.search(re.sub(r"\"[^\"]*\"|'[^']*'", "", command)):
        return "holds a placeholder"
    parts = segments(command)
    if parts is None:
        return "is not a complete shell command"
    program = False
    for words in parts:
        while words and re.match(r"\w+=", words[0]):
            words.pop(0)
        if not words:
            continue
        head = words[0].rsplit("/", 1)[-1]
        rest = words[1:]
        if head in ("uv", "poetry", "pipenv", "cargo", "go", "bundle", "dotnet"):
            if not rest or rest[0] not in ("run", "exec", "build", "vet"):
                return f"runs {head}, which may install or download"
            program = True
        elif head in ("npm", "yarn", "pnpm") and rest[:1] in (["run"], ["start"]):
            program = True
        elif head == "curl":
            if not any(is_local(word) for word in rest):
                return "calls another machine"
            program = True
        elif head in RUNNERS and (rest[:2] in (["-m", "pip"], ["-m", "venv"]) or not rest and len(parts) == 1):
            return f"runs {' '.join(words)}"
        elif head in OTHER:
            return f"runs {head}"
        elif head in ("rm", "mv", "chmod", "cp", "ln") and any(re.match(r"/|~|\.\.", word) for word in rest):
            return "changes files outside the project"
        elif head not in SETUP and head not in ("cd", "export", "source", "."):
            program = True
    return "program" if program else "setup"


def is_local(url: str) -> bool:
    return re.match(r"(?:https?://)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|$)", url) is not None


def curl_step(command: str) -> dict | None:
    """A plain curl call to the project's own server as a request step, None when it is more than that."""
    parts = segments(command.replace("\\\n", " "))
    if not parts or len(parts) != 1 or parts[0][0] != "curl":
        return None
    method, target, headers, body = "", "", {}, None
    words = iter(parts[0][1:])
    for word in words:
        if word in ("-X", "--request"):
            method = next(words, "")
        elif word in ("-H", "--header"):
            name, _, text = next(words, "").partition(":")
            headers[name.strip()] = text.strip()
        elif word in ("-d", "--data", "--data-raw", "--json", "--data-binary"):
            body = next(words, "")
            if word == "--json":
                headers.setdefault("Content-Type", "application/json")
        elif re.fullmatch(r"-[sSivkLf]+|--silent|--include|--verbose|--fail", word):
            continue
        elif re.fullmatch(rf"-X({METHOD})", word):
            method = word[2:]
        elif is_local(word) and not target:
            target = "/" + re.sub(r"^(?:https?://)?[^/]*/?", "", word)
        else:
            return None
    if not target:
        return None
    step: dict = {"request": f"{method or ('POST' if body is not None else 'GET')} {target}"}
    if body is not None and "Content-Type" not in headers and not re.match(r"\s*[\[{]", body):
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    return step | ({"headers": headers} if headers else {}) | ({"body": body} if body is not None else {})


def response(lines: list[str]) -> dict:
    """What a stated HTTP answer says: its status when it opens with one, and its body."""
    status = STATUS_LINE.fullmatch(lines[0].strip()) if lines else None
    if status:
        rest = lines[1:]
        blank = next((i for i, line in enumerate(rest) if not line.strip()), len(rest))
        headed = all(re.match(r"[\w-]+: ", line) for line in rest[:blank])
        body = "\n".join(rest[blank + 1:] if headed else rest).strip("\n")
        return {"status": int(status[1])} | ({"reply": body} if body else {})
    body = "\n".join(lines).strip("\n")
    return {"reply": body} if body else {}


def http_step(lines: list[str]) -> dict:
    """A written-out HTTP request, with the answer when it follows in the same block."""
    [(method, path)] = REQUEST_LINE.findall(lines[0].strip())
    answer = next((i for i, line in enumerate(lines) if i and STATUS_LINE.fullmatch(line.rstrip())), len(lines))
    asked = lines[1:answer]
    blank = next((i for i, line in enumerate(asked) if not re.match(r"[\w-]+: ", line)), len(asked))
    headers = dict(line.split(": ", 1) for line in asked[:blank]
                   if not line.lower().startswith(("host:", "content-length:")))
    body = "\n".join(asked[blank:]).strip("\n")
    step: dict = {"request": f"{method} {path}"}
    step |= ({"headers": headers} if headers else {}) | ({"body": body} if body else {})
    if answer < len(lines):
        step["shown"] = response(lines[answer:])
    return step


def transcript(lines: list[str]) -> list[tuple[str, list[str]]]:
    """The `$ command` lines of a block, each with the lines shown below it."""
    found: list[tuple[str, list[str]]] = []
    rest = iter(lines)
    for line in rest:
        start = re.match(r"\s*\$ (.*)$", line)
        if start:
            found.append((whole_command(start[1], rest), []))
        elif found:
            found[-1][1].append(line)
    return found


def whole_command(command: str, rest: Iterator[str]) -> str:
    """`command` with the lines that belong to it: after a backslash, or up to the end of a heredoc."""
    while command.endswith("\\"):
        command += "\n" + re.sub(r"^\s*> ", "", next(rest, ""))
    heredoc = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", command)
    if heredoc:
        for line in rest:
            line = re.sub(r"^> ", "", line)
            command += "\n" + line
            if line.strip() == heredoc[1]:
                break
    return command


def commands_only(lines: list[str]) -> list[str]:
    """The commands of a shell block without prompts."""
    rest = iter(lines)
    return [whole_command(line.strip(), rest) for line in rest if line.strip() and not line.strip().startswith("#")]


def shown_output(lines: list[str]) -> dict:
    """A stated output, with its exit code when a last line such as `(exit code 2)` names it."""
    lines = [*lines]
    while lines and not lines[-1].strip():
        lines.pop()
    note = EXIT_NOTE.fullmatch(lines[-1].strip()) if lines else None
    shown: dict = {}
    if note:
        shown["exit"] = int(note[1])
        lines.pop()
    text = "\n".join(lines).strip("\n")
    return shown | ({"out": text} if text else {})


class Reader:
    def __init__(self, text: str, root: Path) -> None:
        self.root = root
        self.request = Request()
        self.files: dict[str, str] = {}
        self.blocks = blocks(text)
        self.waiting: dict | None = None  # the last step of a shell block, whose output may be in the next block
        self.since = 0  # paragraphs since then: an output stands close to its command
        for number, block in enumerate(self.blocks):
            self.since += 1
            if self.since > 2:
                self.waiting = None
            if block.fence:
                self.since = 0
                self.fence(block, self.blocks[number - 1] if number else None)
            else:
                self.prose(block)

    # -- code blocks

    def fence(self, block: Block, before: Block | None) -> None:
        said = before.lines[-1].strip() if before and not before.fence else ""
        lang = block.info.split()[0].lower() if block.info else ""
        lines = block.lines
        waiting, self.waiting = self.waiting, None
        if any(re.match(r">>> ", line) for line in lines):
            self.python(block)
        elif any(re.match(r"\s*\$ ", line) for line in lines):
            self.session(block)
        elif REQUEST_LINE.fullmatch(lines[0].strip()):
            step = http_step(lines)
            if STANDS_FOR.search(step["request"].split()[1]):
                self.request.left_out.append(f"line {block.line}: `{lines[0].strip()}` holds a placeholder")
            else:
                self.add([step], block.line, lines[0])
                self.waiting = None if "shown" in step else step
        elif self.file_block(block, said):
            return
        elif lang in SHELL:
            self.waiting = self.steps([(command, []) for command in commands_only(lines)], block)
        elif waiting is not None and lang in OUTPUT:
            said_so = response(lines) if "request" in waiting else shown_output(lines)
            waiting["shown"] = {**waiting.get("shown", {}), **said_so}

    def file_block(self, block: Block, said: str) -> bool:
        """Whether the block is a file's content: one an example is given, or one the last example leaves behind."""
        titled = re.search(rf"(?:title|file|filename)=[\"']?({FILE_NAME})", block.info)
        captions = [next(filter(None, found)) for found in CAPTION.findall(said)]
        ends = said.endswith(":") or said.startswith("#") or CAPTION.fullmatch(said.strip("*#: ")) is not None
        if not titled and not (len(set(captions)) == 1 and ends):
            return False
        name = titled[1] if titled else captions[0]
        text = "\n".join(block.lines).rstrip("\n") + "\n"
        if SOURCE.search(name) or name.startswith("/") or ".." in name:
            return True  # the program's own code, which the project has
        if self.request.examples and WRITTEN.search(said) and not re.search(r"\b(?:given|suppose|with|if)\b", said, re.I):
            self.request.examples[-1].shown_files[name] = text
        else:
            self.files[name] = text
        return True

    def session(self, block: Block) -> None:
        self.waiting = self.steps(transcript(block.lines), block)

    def steps(self, calls: list[tuple[str, list[str]]], block: Block) -> dict | None:
        """Turns commands and their outputs into one example. Returns its last step when no output was stated."""
        steps: list[dict] = []
        before: list[str] = []  # `cd` and `export` act on the commands after them, and each step has its own shell
        files: dict[str, str] = {}
        for command, output in calls:
            shown = shown_output(output)
            if re.fullmatch(r"echo \$\?", command.strip()) and steps and shown.get("out", "").isdigit():
                steps[-1].setdefault("shown", {})["exit"] = int(shown["out"])
                continue
            named = re.fullmatch(rf"cat ({FILE_NAME})", command.strip())
            if named and shown.get("out") and not steps and not SOURCE.search(named[1]) and not (
                    self.root / named[1]).exists():
                files[named[1]] = shown["out"] + "\n"
                continue
            kind = kind_of(command)
            if kind not in ("program", "setup"):
                self.request.left_out.append(f"line {block.line}: `{command.splitlines()[0]}` {kind}")
                if kind == "holds a placeholder":
                    self.rule(f"usage: {command}", block.line)
                continue
            if re.match(r"(?:cd|export|source|\.) ", command):
                folder = re.fullmatch(r"cd (\S+)", command)
                if not folder or (self.root / folder[1]).is_dir() or any(
                        "mkdir" in step["run"] for step in steps if "run" in step):
                    before.append(command)
                continue
            step = curl_step(command) or {"run": " && ".join([*before, command])}
            if shown:
                step["shown"] = response(output) if "request" in step else shown
            steps.append(step)
        self.files |= files
        if not any("request" in step or kind_of(step["run"]) == "program" for step in steps):
            return None
        self.add(steps, block.line, "; ".join(step.get("run") or step["request"] for step in steps))
        return None if "shown" in steps[-1] else steps[-1]

    def python(self, block: Block) -> None:
        try:
            examples = doctest.DocTestParser().get_examples("\n".join(block.lines) + "\n")
        except ValueError as error:
            self.request.left_out.append(f"line {block.line}: {error}")
            return
        self.add([doctest_step(one) for one in examples], block.line, "; ".join(one.source.strip() for one in examples))

    def add(self, steps: list[dict], line: int, text: str) -> None:
        self.request.examples.append(Example(steps, line, text, dict(self.files)))

    # -- prose

    def rule(self, text: str, line: int) -> None:
        text = " ".join(text.split())
        if all(text != one[1] for one in self.request.rules):
            self.request.rules.append(("edge" if EDGE.search(text) else "rule", text, line))

    def prose(self, block: Block) -> None:
        if block.lines[0].lstrip().startswith("#"):
            self.waiting = None  # a new section: a code block there is no answer to one here
            block = Block(False, block.line + 1, block.lines[1:])
        if len(block.lines) > 1 and "|" in block.lines[0] and re.fullmatch(r"[\s|:-]+", block.lines[1]):
            self.table(block)
            return
        status = re.search(r"\b([1-5]\d\d)\b", " ".join(block.lines))
        if self.waiting and "request" in self.waiting and status and re.search(
                r"\b(?:status|respon\w+|returns?|answers?|repl\w+)\b", " ".join(block.lines), re.IGNORECASE):
            self.waiting["shown"] = {"status": int(status[1])}
        for text, line, bullet in self.sentences(block):
            pairs = [(call, out) for call, out in GIVES.findall(text) if self.is_call(call)]
            for call, out in pairs:
                self.steps([(call, [out])], Block(True, line, []))
            for method, target, code in ANSWERS.findall(text):
                if not STANDS_FOR.search(target):
                    pairs.append((target, code))
                    self.add([{"request": f"{method} {target}", "shown": {"status": int(code)}}], line, text)
            if not pairs and len(text.split()) >= 3 and (bullet or RULE.search(text)) and not text.endswith(":"):
                self.rule(text, line)

    def is_call(self, text: str) -> bool:
        """Whether inline code is a command: a program with arguments, not a value or an expression."""
        words = text.split()
        return kind_of(text) == "program" and re.fullmatch(r"(?:\./|\w+=\S+ )*[\w./-]+", words[0]) is not None and (
            len(words) > 1 or "/" in words[0]) and "(" not in words[0] and not re.fullmatch(METHOD, words[0]) and not STANDS_FOR.search(" ".join(words[1:]))

    @staticmethod
    def sentences(block: Block) -> Iterator[tuple[str, int, bool]]:
        items: list[tuple[str, int, bool]] = []
        for number, line in enumerate(block.lines, block.line):
            bullet = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$", line)
            if bullet:
                items.append((bullet[1], number, True))
            elif items:
                items[-1] = (f"{items[-1][0]} {line.strip()}", *items[-1][1:])
            else:
                items.append((line.strip(), number, False))
        for text, number, bullet in items:
            for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z`\"'(])", text):
                yield sentence.strip(), number, bool(bullet)

    def table(self, block: Block) -> None:
        def cells(line: str) -> list[str]:
            return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]

        head = [cell.lower() for cell in cells(block.lines[0])]
        call = next((i for i, cell in enumerate(head) if re.search(r"command|invocation|call|example|input|run", cell)), None)
        out = next((i for i, cell in enumerate(head) if re.search(r"output|result|prints|returns|stdout", cell)), None)
        code = next((i for i, cell in enumerate(head) if re.search(r"exit", cell)), None)
        for number, line in enumerate(block.lines[2:], block.line + 2):
            row = cells(line)
            command = row[call].strip("`") if call is not None and call < len(row) else ""
            if command and "`" in row[call or 0] and (out is not None or code is not None) and self.is_call(command):
                shown = [row[out].strip("`").replace("\\n", "\n")] if out is not None and out < len(row) else []
                if code is not None and code < len(row) and row[code].strip("`").isdigit():
                    shown.append(f"exit {row[code].strip('`')}")
                self.steps([(command, "\n".join(shown).split("\n"))], Block(True, number, []))
            elif sum(map(bool, row)) > 1:
                self.rule(" | ".join(filter(None, row)), number)


def doctest_step(example: doctest.Example) -> dict:
    step: dict = {"python": example.source.rstrip("\n")}
    if example.exc_msg:
        return step | {"shown": {"raises": example.exc_msg.rstrip("\n")}}
    want = example.want.replace("<BLANKLINE>", "").rstrip("\n")
    return step | {"shown": {"out": want}}


def read_request(text: str, root: Path) -> Request:
    return Reader(text, root).request
