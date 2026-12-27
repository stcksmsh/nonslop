"""Whether an HTTP request can change something at an outside service, and how to show it without its values.

Every request that is not plain reading counts as a change, whatever its address looks like: a refund, a deleted chat
message and a repository made public are all just a POST or PATCH. Only what is known to read is let through.
"""
from __future__ import annotations

import ipaddress
import json
import re
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

READING = {"GET", "HEAD", "OPTIONS", "TRACE", "PROPFIND", "REPORT", "SEARCH", "QUERY"}
AWS = re.compile(r"\.amazonaws\.com(\.cn)?$")
AWS_READS = re.compile(r"(Describe|List|Get|BatchGet|Query|Scan|Lookup|Search|Select|AssumeRole|Decode|Head|Filter|Simulate"
                       r"|Estimate|Validate|Check)")
SLACK_READS = re.compile(r"\.(list|info|history|replies|members|test|get\w*)$")
GET_ACTS = re.compile(r"(\w\.|/)(delete|remove|destroy|purge|revoke|terminate|unsubscribe|refund|postMessage)$")
GRAPHQL_TEXT = re.compile(r'"""[\s\S]*?"""|"(\\.|[^"\\\n])*"|#[^\n]*')
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
HIDDEN = "[hidden]"
MOST_NAMES = 60


class Typed(NamedTuple):
    """The requests one command line sends."""
    method: str
    addresses: list[str]
    body: bytes | None              # None when it comes from somewhere that was not read
    headers: list[tuple[str, str]]

    def change(self) -> str:
        found = (change(self.method, address, self.body, self.headers) for address in self.addresses)
        return next(filter(None, found), "")


def this_computer(host: str) -> bool:
    """Whether a host is this computer itself. A name decides nothing: 127.db.example.com is somebody's server."""
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def is_local(address: str) -> bool:
    """Whether a URL or host is this computer. Unknown, such as a variable, counts as outside."""
    try:
        host = urlsplit(address if "://" in address else f"//{address}").hostname or ""
    except ValueError:
        return False
    return host in ("", "host.docker.internal") or this_computer(host)


def graphql(text: str) -> str:
    """A GraphQL document without its strings, comments, variables and arguments: only names are left."""
    text = GRAPHQL_TEXT.sub(" ", text)
    while (shorter := re.sub(r"\([^()]*\)", " ", text)) != text:
        text = shorter
    return re.sub(r"\$\w+", " ", text)


def parsed(text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def documents(found: object) -> list[str]:
    """The GraphQL documents of a body; empty when some of it is something else, such as SQL or the hash of a query."""
    items = found if isinstance(found, list) else [found]
    texts = [str(item.get("query") or "") if isinstance(item, dict) else "" for item in items]
    return texts if all(re.match(r"\s*(\{|(query|mutation|subscription|fragment)\b)", text) for text in texts) else []


def only_reads(host: str, path: str, query: str, text: str, headers: dict[str, str]) -> bool:
    """Whether this POST or the like is known to change nothing."""
    if AWS.search(host):
        actions = re.findall(r"(?:^|&)Action=(\w*)", query) + re.findall(r"(?:^|&)Action=(\w*)", text)
        actions += [headers["x-amz-target"].rpartition(".")[2]] if headers.get("x-amz-target") else []
        return bool(actions) and all(map(AWS_READS.match, actions))
    if host == "slack.com":
        return bool(SLACK_READS.search(path))
    found = parsed(text)
    if path.endswith("/info/lfs/objects/batch"):
        return isinstance(found, dict) and found.get("operation") == "download"
    if path.endswith("token") and ("grant_type=" in text or isinstance(found, dict) and "grant_type" in found):
        return True     # a login fetches its key this way
    if re.search(r"/git-upload-pack$|^/-/npm/v1/security/|/_(search|msearch|count)$", path):
        return True     # git fetch, npm audit, Elasticsearch
    read = documents(found)
    return bool(read) and not any(re.search(r"\b(mutation|subscription)\b", graphql(each)) for each in read)


def change(method: str, address: str, body: bytes | None = b"", headers: Iterable[tuple[str, str]] = ()) -> str:
    """What the request may change there; empty when it only reads or goes to this computer. A body of None is one that
    was not seen, or not to its end."""
    if is_local(address):
        return ""
    try:
        parts = urlsplit(address if "://" in address else f"http://{address}")
        host, path = (parts.hostname or "").rstrip("."), parts.path
    except ValueError:
        host, path, parts = "", "", urlsplit("")
    given = {key.lower(): value for key, value in headers}
    method = (given.get("x-http-method-override") or method).strip("'\"").upper()
    if method == "DELETE":
        return "sends a DELETE request"
    if method not in READING:
        if body is not None and only_reads(host, path, parts.query, body.decode("utf-8", "replace"), given):
            return ""
        return f"sends a {method} request, which can change something there"
    action = re.search(r"(?:^|&)Action=(\w*)", parts.query) if AWS.search(host) else None
    if GET_ACTS.search(path) or action and not AWS_READS.match(action[1]):
        return "sends a request whose address names a change"
    return ""


# as a command line

# The options of each program that take a value: the short ones as letters, then the long ones.
TAKES = {
    "curl": ("AbcCdDeEFHKmoPQrtTuUwxXyYz", "url request header config output user user-agent referer cookie cookie-jar max-time"
             " connect-timeout retry retry-delay retry-max-time write-out proxy proxy-user cert key cacert capath resolve range"
             " data data-raw data-binary data-ascii data-urlencode json form form-string upload-file oauth2-bearer aws-sigv4"
             " limit-rate interface dump-header connect-to max-redirs output-dir"),
    "wget": ("aABDeIiloOPQRtTUwX", "method post-data post-file body-data body-file header output-document user password user-agent"
             " tries timeout directory-prefix input-file"),
    "http": ("aApos", "auth auth-type output timeout session session-read-only proxy verify cert cert-key pretty style print raw"
             " max-redirects"),
}
SAME = {"curlie": "curl", "https": "http", "xh": "http", "xhs": "http"}
METHOD = re.compile(r"[A-Z]+|delete|post|put|patch|get|head|options")
FILES = {"upload-file", "T", "post-file", "body-file", "config", "K", "input-file", "i"}


def split_options(argv: list[str], short: str, long: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The options with their values, and the other words."""
    valued = set(long.split())
    options, words, rest = [], [], iter(argv[1:])
    for word in rest:
        if word.startswith("--"):
            name, mark, value = word[2:].partition("=")
            options.append((name, value if mark or name not in valued else next(rest, "")))
        elif word.startswith("-") and len(word) > 1:
            for at, letter in enumerate(word[1:], 2):
                if letter in short:
                    options.append((letter, word[at:].removeprefix("=") or next(rest, "")))
                    break
                options.append((letter, ""))
        else:
            words.append(word)
    return options, words


def typed(prog: str, argv: list[str], heredocs: list[str]) -> Typed | None:
    """What curl, wget or httpie would send."""
    prog = SAME.get(prog, prog)
    if prog not in TAKES:
        return None
    options, words = split_options(argv, *TAKES[prog])
    given = dict(options)
    headers = [(key, value.strip()) for name, line in options if name in ("H", "header") for key, _, value in (line.partition(":"),)]
    sent = [value for name, value in options if re.match(r"d$|data|json$|post-data$|body-data$|raw$", name)]
    known = not FILES & given.keys()
    method = given.get("X") or given.get("request") or given.get("method") or ""
    if prog == "http":
        method = words.pop(0) if words and METHOD.fullmatch(words[0]) else ""
        items = [word for word in words[1:] if re.match(r"[^:=]+(:=|=(?!=)|@)", word)]
        known, sent, words = known and not items, sent + items, words[:1]
        words = ["localhost" + word for word in words if word.startswith(":")] or words
    elif prog == "curl":
        words += [value for name, value in options if name == "url"]
        words += ["$file"] if {"K", "config"} & given.keys() else []    # the address may be in there
        if {"F", "form", "form-string"} & given.keys():
            known, sent = False, [*sent, ""]
        if {"G", "get"} & given.keys():
            words, sent = [f"{word}?{'&'.join(sent)}" for word in words], []
    if "@-" in sent and heredocs:
        sent[sent.index("@-")] = heredocs[-1]
    known = known and not any(value.startswith("@") or "$" in value and '"query"' not in value for value in sent)
    if not method:
        method = "PUT" if {"T", "upload-file"} & given.keys() else "POST" if sent or not known else "GET"
    return Typed(method, words, "&".join(sent).encode("utf-8", "surrogateescape") if known else None, headers)


# showing one

def guessable(word: str) -> bool:
    """Whether a word is a name or a number, not a key. The id of what gets deleted has to stay readable."""
    return bool(UUID.fullmatch(word)) or len(word) < 32 or not re.search(r"\d", word) and len(word) < 64


def keys(found: object) -> Iterator[str]:
    if isinstance(found, dict):
        for key, value in found.items():
            yield str(key)
            yield from keys(value)
    elif isinstance(found, list):
        for value in found:
            yield from keys(value)


def names(body: bytes) -> str:
    """The names of what a body carries, never a value."""
    text = body.decode("utf-8", "replace")
    found = parsed(text)
    pairs = [pair.partition("=") for pair in text.strip().split("&")]
    if isinstance(found, (dict, list)):
        named = list(keys(found))
        named += [word for each in documents(found) for word in re.findall(r"[A-Za-z_]\w*", graphql(each))]
    elif parts := re.findall(r'form-data;[^\r\n]*?\bname="([^"\r\n]*)"', text):
        named = parts
    elif all(re.fullmatch(r"[\w.%+\[\]-]+", name) and mark and value[:1] != "=" for name, mark, value in pairs):
        named = [unquote(name) for name, _, _ in pairs]
    else:
        return f"{len(body)} bytes of other data"
    named = list(dict.fromkeys(word if guessable(word) else HIDDEN for word in named))
    return ", ".join(named[:MOST_NAMES]) + (f" and {len(named) - MOST_NAMES} more" if len(named) > MOST_NAMES else "")


def plain_address(address: str) -> str:
    """The address without login, without the values of its parameters and without a key in its path."""
    try:
        parts = urlsplit(address)
        where = f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname or ""
    except ValueError:
        return HIDDEN
    path, hook = [], False
    for word in parts.path.split("/"):
        secret = hook or not guessable(word) or re.match(r"bot\d+:", word)  # Telegram
        path.append(HIDDEN if secret and word else word)
        hook = hook or word in ("services", "webhooks") and ("hook" in where or "discord" in where)
    asked = [name if guessable(name) else HIDDEN for name, _, _ in (each.partition("=") for each in parts.query.split("&"))]
    return f"{parts.scheme}://{where}{'/'.join(path)}" + ("?" + "&".join(f"{name}={HIDDEN}" for name in asked) if parts.query else "")


def shown(method: str, address: str, headers: Iterable[tuple[str, str]], body: bytes, whole: bool) -> str:
    """What is sent where. The agent reads this too, and it is kept, so no value is in it."""
    rows = [f"{method} {plain_address(address)}",
            "headers: " + ", ".join(key if guessable(key) else HIDDEN for key, _ in headers)]
    if body:
        rows.append(f"body: {names(body) if whole else f'more than {len(body)} bytes'}")
    return "\n".join([*rows, "(only names are shown, because the values can hold passwords and keys)"])
