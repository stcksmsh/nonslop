"""Holds the actions no undo can take back until a person says yes: cloud deletes, API DELETE calls, publishing.

`outside` reads a tool call and names what in it leaves this computer for good. It reads the command as written: a
script or program that makes the same call by itself is not seen here (the gateway sees it, where it is turned on).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from typing import TYPE_CHECKING

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "slopstop"))

import shellcmd
import undo_client
import undo_requests

if TYPE_CHECKING:
    from undo_store import Store

READ_SECONDS = 2.0
APPROVED_FOR = 3600         # an approval is for one identical request within this time
SHOWN = 4000
NOBODY_ASKED = {"bypassPermissions", "dontAsk"}     # modes in which a question reaches nobody

# Program -> what its words (options left out) must match, and what that does.
RULES: dict[str, list[tuple[str, str]]] = {
    "terraform": [(r"^(destroy|apply)\b", "changes or destroys real infrastructure"),
                  (r"^(state (rm|push)|workspace delete|force-unlock)\b", "changes the shared infrastructure state")],
    "pulumi": [(r"^(destroy|up|update)\b", "changes or destroys real infrastructure"),
               (r"^(state delete|stack rm)\b", "changes the shared infrastructure state")],
    "cdk": [(r"\b(destroy|deploy)\b", "changes or destroys real infrastructure")],
    "aws": [(r"\b(batch-)?(delete|terminate|destroy|deregister|purge|revoke|release|remove)(-[a-z]|\b)", "deletes in AWS"),
            (r"\bs3 (rm|rb|mv)\b", "deletes in S3"), (r"\bschedule-key-deletion\b", "deletes a key in AWS")],
    "gcloud": [(r"\b(delete|destroy|purge|remove-[a-z-]+)\b", "deletes in Google Cloud"),
               (r"\bstorage rm\b", "deletes in Google Cloud Storage"),
               (r"\b(app|run|functions) deploy\b", "deploys to Google Cloud")],
    "gsutil": [(r"\b(rm|rb|mv)\b", "deletes in Google Cloud Storage")],
    "bq": [(r"\brm\b", "deletes in BigQuery")],
    "az": [(r"\b(delete|purge|delete-batch|remove)\b", "deletes in Azure")],
    "doctl": [(r"\b(delete|destroy|rm|d)\b", "deletes at DigitalOcean")],
    "hcloud": [(r"\bdelete\b", "deletes at Hetzner")],
    "linode-cli": [(r"\b(delete|rm)\b", "deletes at Linode")],
    "heroku": [(r"(:destroy|:reset|:remove|:unset|:delete)\b", "deletes at Heroku")],
    "fly": [(r"\b(destroy|delete|remove)\b", "deletes at Fly"), (r"^deploy\b", "deploys to Fly")],
    "railway": [(r"^(down|delete|remove)\b", "deletes at Railway"), (r"^up\b", "deploys to Railway")],
    "vercel": [(r"^(rm|remove|\S+ (rm|remove))\b", "deletes at Vercel"), (r"^(deploy|promote|rollback)\b", "deploys to Vercel")],
    "netlify": [(r"(:delete|:unset)\b", "deletes at Netlify"), (r"^deploy\b", "deploys to Netlify")],
    "wrangler": [(r"\bdelete\b", "deletes at Cloudflare"), (r"^(deploy|publish|pages deploy)\b", "deploys to Cloudflare")],
    "firebase": [(r"(:delete|:disable|:remove)\b", "deletes at Firebase"), (r"^deploy\b", "deploys to Firebase")],
    "supabase": [(r"\b(delete|remove)\b", "deletes at Supabase"), (r"^db push\b", "changes the linked Supabase database")],
    "eksctl": [(r"^delete\b", "deletes a cluster")],
    "kubectl": [(r"^(delete|drain|replace)\b", "deletes in a cluster")],
    "helm": [(r"^(uninstall|delete|un|del)\b", "removes a release from a cluster")],
    "npm": [(r"^(publish|unpublish|deprecate|dist-tag (add|rm)|owner (add|rm)|access)\b", "publishes to npm")],
    "yarn": [(r"^(publish|npm publish|npm tag|unpublish)\b", "publishes to npm")],
    "twine": [(r"^upload\b", "publishes to PyPI")],
    "uv": [(r"^publish\b", "publishes to PyPI")],
    "poetry": [(r"^publish\b", "publishes to PyPI")],
    "flit": [(r"^publish\b", "publishes to PyPI")],
    "cargo": [(r"^(publish|yank|owner)\b", "publishes to crates.io")],
    "gem": [(r"^(push|yank|owner)\b", "publishes to RubyGems")],
    "docker": [(r"^(push|image push|manifest push|compose push)\b", "publishes an image")],
    "mvn": [(r"\b(deploy|release:perform)\b", "publishes a package")],
    "gradle": [(r"\bpublish", "publishes a package")],
    "dotnet": [(r"^nuget (push|delete)\b", "publishes a package")],
    "vsce": [(r"^(publish|unpublish)\b", "publishes an extension")],
    "goreleaser": [(r"^release\b", "publishes a release")],
    "gh": [(r"^release (create|delete|edit|upload|delete-asset)\b", "changes a public release"),
           (r"^repo (delete|archive|rename|edit)\b", "changes the repository on GitHub"),
           (r"^(issue|label|secret|variable|gist|run|cache|codespace|ssh-key|gpg-key) (delete|remove)\b", "deletes on GitHub")],
}
SAME = {"tofu": "terraform", "terragrunt": "terraform", "flyctl": "fly", "oc": "kubectl", "k": "kubectl", "pnpm": "npm",
        "bun": "npm", "hatch": "poetry", "pdm": "poetry", "podman": "docker", "nerdctl": "docker", "ovsx": "vsce",
        "gradlew": "gradle", "ntl": "netlify", "mvnw": "mvn"}
UNREAD = re.compile(r"\b(DELETE|" + "|".join(sorted({*RULES, *SAME} - {"k"})) + r")\b")
UNREAD_REASON = "names a program that acts outside this computer, in a command too tangled to read"
REHEARSALS = {"--dry-run", "--dryrun", "--dry-run=client", "--dry-run=server", "--snapshot", "--help", "-h"}
SQL = re.compile(r"\b(drop\s+(table|database|schema|view|index|type|column|user|role)|truncate|delete\s+from|flushall"
                 r"|flushdb|dropdatabase|deletemany|\.drop\()", re.I)
REMOTE = re.compile(r"\b(rm|rmdir|shred|mkfs\S*|dropdb|truncate|shutdown|reboot|poweroff|userdel|drop\s+(table|database))\b",
                    re.I)
IN_CODE = re.compile(r"""\b(requests|httpx|session|client|axios|http|got|ky)\.delete\(|method['"]?\s*[:=]\s*['"]DELETE['"]
                     |-Method\s+['"]?Delete\b|request\(\s*['"]DELETE['"]""", re.I | re.X)
SENDS_IN_CODE = re.compile(r"""\b(requests|httpx|session|client|axios|http|got|ky)\.(post|put|patch)\(
                           |method['"]?\s*[:=]\s*['"](POST|PUT|PATCH)['"]|-Method\s+['"]?(Post|Put|Patch|Merge)\b
                           |request\(\s*['"](POST|PUT|PATCH)['"]|(urlopen|Request)\([^)]*,\s*(data=|b['"])
                           |\.(sendmail|send_message)\(""", re.I | re.X)
TEST_CLIENT = re.compile(r"""\bclient\.(post|put|patch)\(\s*['"]/""")
CODE_RUNNERS = re.compile(r"^(python[\d.]*|node|deno|bun|ruby|perl|php|pwsh|powershell)$")
MAILERS = {"mail", "mailx", "sendmail", "mutt", "msmtp", "swaks"}

# The command lines of services: how many words may stand before one that reads, and what else is harmless there. All
# else counts as a change.
READ_WORD = (r"(describe|list|ls|get|batch-get|show|search|query|scan|lookup|view|status|info|logs?|tail|help|version|diff|cat"
             r"|whoami|validate|estimate|simulate|wait|explain|top|presign|du|stat|history|read|download|pull|open|dev|login|logout)")
READS: dict[str, tuple[int, str]] = {
    "aws": (1, "configure|sso|sts|eks update-kubeconfig|s3api head-\\S+"),
    "gcloud": (5, "auth|config|components|init|topic"), "gsutil": (0, "config|hash"), "bq": (0, "head|init"),
    "az": (5, "account|config|configure|find|interactive"), "doctl": (4, "auth"), "hcloud": (2, "context"),
    "linode-cli": (1, "configure"), "heroku": (1, "auth|(apps|config|ps|addons|pg|releases|domains|access|features|local)$"),
    "fly": (2, "auth|doctor|(apps|secrets|releases|volumes)$"),
    "railway": (0, "link|unlink|variables$|environment|shell"), "vercel": (1, "build|link|inspect|env pull|init|switch"),
    "netlify": (1, "build|link|unlink|init|watch"), "wrangler": (3, "build|init|types|docs|check"),
    "firebase": (1, "emulators|init|use|serve|setup|(functions|hosting|firestore)? ?shell"), "eksctl": (0, "utils"),
    "kubectl": (0, "api-resources|api-versions|cluster-info|config|auth|port-forward|proxy|events|kustomize|completion"),
    "helm": (0, "template|lint|repo|dependency|dep|package|env|completion|create"),
    "gh": (1, "auth|config|extension|alias|completion|browse|status|search|repo (clone|fork|set-default)|run watch"
              "|pr (create|edit|ready|close|reopen|comment|checkout|review|checks|update-branch)"
              "|issue (create|edit|close|reopen|comment|develop)"),
    "stripe": (1, "config|listen|samples|resources|completion"),
    "twilio": (3, "config|profiles|plugins|autocomplete"),
}
FETCHES = re.compile(r"\b(cp|sync) (s3|gs)://\S+ (?!s3://|gs://)")     #from the bucket to this computer

SQL_CLIENTS = {"psql", "mysql", "mariadb", "mongosh", "mongo", "redis-cli", "valkey-cli", "sqlcmd", "cockroach", "dropdb",
               "createdb", "pg_restore", "mysqladmin", "mysqlimport", "mongorestore", "mongoimport"}
PG_HOST = ("PGHOSTADDR", "PGHOST", "PGSERVICE")
HOST_NAMES = dict.fromkeys(("mysql", "mariadb", "mysqladmin", "mysqlimport"), ("MYSQL_HOST",)) | {
    "cockroach": ("COCKROACH_URL", "COCKROACH_HOST")} | dict.fromkeys(
    ("mongosh", "mongo", "mongorestore", "mongoimport", "redis-cli", "valkey-cli", "sqlcmd"), ())
STATEMENT = {"-c", "--command", "-e", "--execute", "--eval", "-Q"}
ASKS = re.compile(r"(select|show|explain|describe|desc|with|table|values|use|set|begin|commit|rollback|\\(d|l|conninfo|x|q|pset)"
                  r"\S*)\b", re.I)
WRITES = re.compile(r"\b(insert|update|delete|merge|into|analyze|call|drop|alter|create|global|password)\b", re.I)
MONGO_READS = re.compile(r"find|findOne|count\w*|estimatedDocumentCount|distinct|get\w+|stats|limit|sort|skip|toArray|pretty|forEach"
                         r"|project|explain|hello")
REDIS_READS = re.compile(r"get|mget|keys|scan|hget|hgetall|hkeys|info|ttl|pttl|type|exists|llen|lrange|smembers|scard|sscan|hscan"
                         r"|zscan|zrange|zcard|dbsize|ping|xlen|xrange|strlen|time|stat|bigkeys|latency", re.I)

TOOL_VERBS = {"delete", "remove", "destroy", "drop", "purge", "revoke", "terminate", "publish", "unpublish", "send", "wipe",
              "truncate", "refund", "charge", "transfer", "pay", "merge", "deploy", "cancel", "post", "forward", "reply", "share",
              "invite", "reset", "grant", "approve", "submit", "buy", "order", "book", "trash", "rotate", "disable", "deactivate",
              "ban", "unsubscribe", "notify", "email"}
TOOL_READS = {"get", "list", "search", "read", "find", "fetch", "describe", "show", "view", "query", "check", "count"}
TALKERS = {"grep", "rg", "ag", "echo", "printf", "git", "gh"}      # they only speak of it


def value_of(argv: list[str], names: tuple[str, ...]) -> str:
    """The value of the first of these options: `-X V`, `-XV`, `--request V`, `--request=V`."""
    for index, word in enumerate(argv):
        for name in names:
            if word == name:
                return argv[index + 1] if index + 1 < len(argv) else ""
            if name.startswith("--") and word.startswith(name + "="):
                return word[len(name) + 1:]
            if not name.startswith("--") and word.startswith(name) and len(word) > len(name):
                return word[len(name):].removeprefix("=")
    return ""


def git_push(cmd: shellcmd.Simple) -> str:
    call = shellcmd.git_call(cmd)
    if call is None or call.sub != "push":
        return ""
    refs = [arg for arg in call.args if not arg.startswith("-")][1:]
    if any(arg in ("-d", "--delete", "--mirror", "--prune") for arg in call.args) or any(r.startswith(":") for r in refs):
        return "deletes branches or tags on the remote"
    if any(arg == "-f" or arg.startswith("--force") for arg in call.args) or any(r.startswith("+") for r in refs):
        return "overwrites history on the remote"
    return ""


def gh_api(argv: list[str]) -> str:
    """`gh api`, judged as the request it sends."""
    fields = [argv[at + 1] for at, word in enumerate(argv[:-1]) if word in ("-f", "-F", "--field", "--raw-field")]
    fields += [word.partition("=")[2] for word in argv if word.startswith(("--field=", "--raw-field="))]
    pairs = {name: value for name, _, value in (field.partition("=") for field in fields)}
    method = value_of(argv, ("-X", "--method")) or ("POST" if fields or value_of(argv, ("--input",)) else "GET")
    path = next((word for word in argv[2:] if "/" in word or word == "graphql"), "")
    body = None if value_of(argv, ("--input",)) else json.dumps(pairs).encode()
    return undo_requests.change(method, f"https://api.github.com/{path.lstrip('/')}", body)


# databases

def server(prog: str, cmd: shellcmd.Simple, known: dict[str, str]) -> str:
    """The database server on another computer that this client talks to; empty for one here."""
    argv = cmd.argv
    env = {**os.environ, **known, **cmd.env}
    named = [value_of(argv, ("--host", "--uri", "--url", "-S" if prog == "sqlcmd" else "-h"))]
    named += [value_of(argv, ("-u",))] if prog in ("redis-cli", "valkey-cli") else []
    for word in [value_of(argv, ("-d", "--dbname")), *argv[1:]]:
        text = expand(word, env)
        named += re.findall(r"\b(?:host|hostaddr|service)\s*=\s*([^\s']+)", text) if "://" not in text else [text]
        named += [text] if text.startswith("$") or prog in ("mongosh", "mongo") and re.match(r"[\w-]+(\.[\w-]+)*[:/]", text) else []
    if not any(named):
        named = [env[name] for name in HOST_NAMES.get(prog, PG_HOST) if env.get(name)]
    named = [expand(word, env) for word in named if word]
    return next((word for word in named if not word.startswith("/") and not undo_requests.is_local(word)), "")


def expand(word: str, env: dict[str, str]) -> str:
    """The word with the variables that are known; the others stay, and count as outside."""
    return re.sub(r"\$\{?(\w+)\}?", lambda found: env.get(found[1], found[0]), word)


def sql_client(prog: str, cmd: shellcmd.Simple, known: dict[str, str]) -> str:
    argv = cmd.argv
    if not {"--version", "-V", "--help", "-l", "--list"}.isdisjoint(argv):
        return ""
    where = server(prog, cmd, known)
    if not where:
        return ""
    where = undo_requests.plain_address(where) if "://" in where else where
    if SQL.search(" ".join([*argv[1:], *cmd.heredocs])) or prog == "dropdb":
        return f"deletes data on {where}"
    if prog in ("redis-cli", "valkey-cli"):
        options, words = undo_requests.split_options(argv, "hpanu", "user pass")
        read = bool(REDIS_READS.fullmatch(words[0] if words else " ".join(name for name, _ in options if len(name) > 1)))
    else:
        said = [argv[at + 1] for at, word in enumerate(argv[:-1]) if word in STATEMENT] + cmd.heredocs
        said += [word.partition("=")[2] for word in argv if word.startswith(("--command=", "--execute=", "--eval="))]
        said += [word[2:] for word in argv if re.match(r"-[ceQ].", word)]
        read = bool(said) and not cmd.reads and all(map(only_asks, said))
    return "" if read else f"can change data on {where}"


def only_asks(text: str) -> bool:
    """Whether statements only read. Functions that a SELECT calls are not looked into."""
    if calls := re.findall(r"\.(\w+)\(", text):
        return all(map(MONGO_READS.fullmatch, calls))
    parts = [part.strip() for part in re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S).split(";")]
    return all(ASKS.match(part) and not WRITES.search(part) for part in parts if part)


# one command

def after_options(argv: list[str]) -> list[str]:
    """The words from the subcommand on, when each option before it takes a value: `kubectl -n prod delete x`."""
    at = 1
    while at < len(argv) and argv[at].startswith("-"):
        at += 1 if "=" in argv[at] else 2
    return argv[at:]


def cloud(prog: str, argv: list[str], words: tuple[str, str]) -> str:
    """The same for the command line of a service: what is not known to read counts as a change."""
    if prog == "gh" and words[1].startswith("api"):
        return gh_api(argv)
    if prog not in READS or not words[0] or prog in ("aws", "gsutil") and FETCHES.search(words[0]):
        return ""
    depth, more = READS[prog]
    reads = re.compile(rf"({more})( |$)|([a-z][\w-]* ){{0,{depth}}}{READ_WORD}(-\S+)?( |$)")
    return "" if any(reads.match(re.sub(r"(?<=[a-z]):(?=[a-z])", " ", text)) for text in words) else f"changes something through {prog}"


def in_code(text: str) -> str:
    """A request written out in a program that stands on the command line."""
    addresses = re.findall(r"""https?://[^\s'"`)]+""", text)
    if addresses and all(map(undo_requests.is_local, addresses)):
        return ""
    if IN_CODE.search(text):
        return "sends a DELETE request" if re.search(r"delete", text, re.I) else "sends a request that can change something"
    if not addresses and TEST_CLIENT.search(text):
        return ""
    return "sends a request that can change something" if SENDS_IN_CODE.search(text) else ""


def simple_outside(cmd: shellcmd.Simple, known: dict[str, str]) -> str:
    """What one command does outside this computer that cannot be taken back; empty when nothing known."""
    prog = cmd.prog.removesuffix(".exe").removesuffix(".cmd")
    argv = cmd.argv
    if not argv or not REHEARSALS.isdisjoint(argv) and prog not in SQL_CLIENTS | {"docker"}:
        return ""
    if CODE_RUNNERS.match(prog) and argv[1:2] == ["-m"] and len(argv) > 2:
        prog, argv = argv[2], argv[2:]
    elif prog == "uvx" and len(argv) > 1:
        prog, argv = argv[1], argv[1:]
    prog = SAME.get(prog, prog)
    words = " ".join(word for word in argv[1:] if not word.startswith("-"))
    shifted = " ".join(word for word in after_options(argv) if not word.startswith("-"))
    for pattern, reason in RULES.get(prog, ()):
        if re.search(pattern, words) or re.search(pattern, shifted):
            return reason
    if prog == "aws" and "--delete" in argv and " sync " in f" {words} ":
        return "deletes in S3"
    if prog == "vercel" and ("--prod" in argv or not words):
        return "deploys to Vercel"
    if prog == "docker" and "build" in words and "--push" in argv:
        return "publishes an image"
    if request := undo_requests.typed(prog, [expand(word, known) for word in argv], cmd.heredocs):
        return request.change()
    if prog == "git":
        return git_push(cmd)
    if prog in SQL_CLIENTS:
        return sql_client(prog, cmd, known)
    if prog == "ssh" and REMOTE.search(" ".join(argv[2:] + cmd.heredocs)):
        return "deletes on another computer"
    if prog == "rsync" and any(w.startswith("--del") for w in argv) and re.match(r"[\w.@-]+:", argv[-1]):
        return "deletes on another computer"
    if prog in MAILERS:
        return "sends mail"
    if CODE_RUNNERS.match(prog):
        found = in_code(" ".join([*argv[1:], *cmd.heredocs]))
    else:
        found = cloud(prog, argv, (words, shifted))
    return found or own_store(prog, " ".join([*argv, *cmd.heredocs]))


def own_store(prog: str, text: str) -> str:
    """An agent's own yes to a held request, or its hand in the undo history. Stops the plain forms, not a disguised one."""
    if prog in TALKERS:
        return ""
    if re.search(r"(nonslop\S*\s+undo|undo_(cli|client|keeper))\b[\s\S]*\b(approve|clean)\b", text):
        return "is yours to decide: it approves a held request or deletes undo history"
    home = undo_client.state_home()
    short = home.replace(os.path.expanduser("~"), "", 1)
    if home in text or re.search(r"(~|\$\{?HOME\}?)" + re.escape(short), text) or "NONSLOP_UNDO_HOME" in text:
        return "touches the undo history itself"
    return ""


def tool_outside(name: str) -> str:
    """The same for an MCP tool, by its name: that is all a stranger's tool says about itself."""
    parts = [part.lower() for part in re.findall(r"[A-Z]?[a-z]+|[A-Z]+", name.split("__")[-1])]
    found = [part for part in parts if part in TOOL_VERBS]
    return f"asks {name.split('__')[1]} to {found[0]}" if found and parts[0] not in TOOL_READS and name.count("__") >= 2 else ""


def outside(payload: dict) -> tuple[str, str] | None:
    """(the exact request, what it does) when the call leaves this computer for good."""
    tool = str(payload.get("tool_name") or "")
    given = payload.get("tool_input")
    given = given if isinstance(given, dict) else {}
    if tool.startswith("mcp__"):
        reason = tool_outside(tool)
        return (f"{tool} {json.dumps(given, ensure_ascii=False)}", reason) if reason else None
    command = str(given.get("command") or "")
    if tool not in ("Bash", "PowerShell") or not command:
        return None
    if tool == "PowerShell" and (reason := in_code(command)):
        return command, reason
    try:
        simples = shellcmd.commands(command, time.monotonic() + READ_SECONDS)[0]
    except (shellcmd.OutOfTime, ValueError, RecursionError):
        return (command, UNREAD_REASON) if UNREAD.search(command) else None
    known: dict[str, str] = {}
    reasons = []
    for simple in simples:
        reasons.append(simple_outside(simple, known))
        if simple.prog in ("", "export"):       # `export PGHOST=x; psql ...`
            known |= simple.env | dict(word.split("=", 1) for word in simple.argv[1:] if "=" in word)
    reasons = list(dict.fromkeys(filter(None, reasons)))
    return (command, " and ".join(reasons)) if reasons else None


def decision(verdict: str, request: str, reason: str, more: str = "") -> dict:
    shown = request if len(request) <= SHOWN else f"{request[:SHOWN]} ... ({len(request) - SHOWN} more characters)"
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": verdict,
        "permissionDecisionReason": f"undo cannot take this back: it {reason}.{more}\nExact request:\n{shown}"}}


def judge_alone(payload: dict) -> dict | None:
    """Without the undo process there is nowhere to note an approval, so a mode that asks nobody gets a no."""
    found = outside(payload)
    if found is None:
        return None
    return decision("deny" if payload.get("permission_mode") in NOBODY_ASKED else "ask", *found)


class Holds:
    """The held requests and what the person said to each."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.asked: dict[str, int] = {}     # tool call -> its hold, while the session shows the question

    def judge(self, payload: dict) -> dict | None:
        found = outside(payload)
        if found is None:
            return None
        request, reason = found
        number, state = self.note(f"{payload.get('cwd')}\0{payload.get('tool_name')}\0{request}", request, reason)
        if state == "approved":
            return None
        if payload.get("permission_mode") in NOBODY_ASKED:
            return decision("deny", request, reason,
                            f" This mode asks nobody, so it waits as hold {number}. The user can run"
                            f" `nonslop undo approve {number}` in a terminal; then run the same command again.")
        self.asked[str(payload.get("tool_use_id"))] = number
        return decision("ask", request, reason)

    def ran(self, payload: dict) -> None:
        """The person said yes to the session's question."""
        self.settle([self.asked.pop(str(payload.get("tool_use_id")), 0)], "allowed")

    def stopped(self) -> None:
        self.settle(list(self.asked.values()), "not run")
        self.asked.clear()

    def settle(self, numbers: list[int], state: str) -> None:
        if any(numbers):
            self.store.begin()
            self.store.db.executemany("UPDATE holds SET state=?,decided=? WHERE id=? AND state='waiting'",
                                      [(state, time.time(), number) for number in numbers])
            self.store.commit()

    def hold(self, request: dict) -> dict:
        """A request the gateway holds. Its key matches nothing, so its approval serves this request only."""
        number, _ = self.note(os.urandom(16).hex(), str(request["request"]), str(request["reason"]))
        return {"hold": number}

    def hold_state(self, request: dict) -> dict:
        row = self.store.db.execute("SELECT state FROM holds WHERE id=?", (request["hold"],)).fetchone()
        return {"state": row[0] if row else "refused"}

    def note(self, key_text: str, request: str, reason: str) -> tuple[int, str]:
        """The hold of this request. An approval is used up by the call that finds it."""
        key = hashlib.sha256(key_text.encode("utf-8", "surrogateescape")).hexdigest()
        db = self.store.db
        self.store.begin()
        row = db.execute("SELECT id FROM holds WHERE key=? AND state='approved' AND decided>?",
                         (key, time.time() - APPROVED_FOR)).fetchone()
        if row:
            db.execute("UPDATE holds SET state='used' WHERE id=?", row)
            state = "approved"
        else:
            row = db.execute("SELECT id FROM holds WHERE key=? AND state='waiting'", (key,)).fetchone()
            row = row or (db.execute("INSERT INTO holds(at,key,request,reason,state) VALUES(?,?,?,?,'waiting')",
                                     (time.time(), key, request, reason)).lastrowid,)
            state = "waiting"
        self.store.commit()
        return row[0], state

    def holds(self, _request: dict) -> dict:
        rows = self.store.db.execute("SELECT id,at,request,reason,state,decided FROM holds ORDER BY id DESC LIMIT 50")
        names = ("id", "at", "request", "reason", "state", "decided")
        return {"holds": [dict(zip(names, row, strict=True)) for row in rows]}

    def approve(self, request: dict) -> dict:
        return self.decide(request, "approved")

    def refuse(self, request: dict) -> dict:
        return self.decide(request, "refused")

    def decide(self, request: dict, state: str) -> dict:
        number = int(request.get("hold") or 0)
        self.store.begin()
        done = self.store.db.execute("UPDATE holds SET state=?,decided=? WHERE id=? AND state='waiting'",
                                     (state, time.time(), number)).rowcount
        self.store.commit()
        if not done:
            return {"error": f"no request is waiting under number {number}; `nonslop undo holds` lists them"}
        return {"hold": number, "state": state}
