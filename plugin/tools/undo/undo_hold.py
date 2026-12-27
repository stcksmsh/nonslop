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
from urllib.parse import urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "slopstop"))

import shellcmd
import undo_client

if TYPE_CHECKING:
    from undo_store import Store

READ_SECONDS = 2.0
APPROVED_FOR = 3600         # an approval is for one identical request within this time
SHOWN = 4000
NOBODY_ASKED = {"bypassPermissions", "dontAsk"}     # modes in which a question reaches nobody
LOCAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal", ""}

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
CODE_RUNNERS = re.compile(r"^(python[\d.]*|node|deno|bun|ruby|perl|php|pwsh|powershell)$")
SQL_CLIENTS = {"psql", "mysql", "mariadb", "mongosh", "mongo", "redis-cli", "valkey-cli", "sqlcmd", "cockroach"}
MAILERS = {"mail", "mailx", "sendmail", "mutt", "msmtp", "swaks"}
TOOL_VERBS = {"delete", "remove", "destroy", "drop", "purge", "revoke", "terminate", "publish", "unpublish", "send", "wipe",
              "truncate", "refund", "charge", "transfer", "pay", "merge", "deploy"}


def is_local(address: str) -> bool:
    """Whether a URL or host is this computer. Unknown, such as a variable, counts as outside."""
    host = urlsplit(address if "://" in address else f"//{address}").hostname or ""
    return host in LOCAL or host.startswith("127.") or host.endswith(".localhost")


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


def http_delete(prog: str, argv: list[str]) -> bool:
    if prog in ("curl", "curlie"):
        method = value_of(argv, ("-X", "--request"))
        short = next((w for w in argv if re.fullmatch(r"-[a-zA-Z]*X", w)), "")  # `-sX DELETE`
        if not method and short:
            method = value_of(argv, (short,))
        addresses = [w for w in argv[1:] if "://" in w or w.startswith(("$", "localhost", "127.")) or re.match(r"[\w-]+\.\w", w)]
    elif prog == "wget":
        method = value_of(argv, ("--method",))
        addresses = [w for w in argv[1:] if not w.startswith("-")]
    elif prog in ("http", "https", "xh", "xhs"):
        words = [w for w in argv[1:] if not w.startswith("-")]
        method, addresses = (words[0], words[1:2]) if words else ("", [])
        addresses = ["localhost" if w.startswith(":") else w for w in addresses]  # httpie's `:8000/x`
    else:
        return False
    return method.strip("'\"").upper() == "DELETE" and not (addresses and all(map(is_local, addresses)))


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


def sql_client(prog: str, cmd: shellcmd.Simple) -> str:
    text = " ".join([*cmd.argv[1:], *cmd.heredocs])
    if not SQL.search(text):
        return ""
    host = value_of(cmd.argv, ("-h", "--host", "--uri", "-S"))
    urls = [word for word in cmd.argv[1:] if "://" in word or word.startswith("$")]
    outside = [address for address in (host, *urls) if address and not address.startswith("/") and not is_local(address)]
    return f"deletes data on {outside[0]}" if outside else ""


def after_options(argv: list[str]) -> list[str]:
    """The words from the subcommand on, when each option before it takes a value: `kubectl -n prod delete x`."""
    at = 1
    while at < len(argv) and argv[at].startswith("-"):
        at += 1 if "=" in argv[at] else 2
    return argv[at:]


def simple_outside(cmd: shellcmd.Simple) -> str:
    """What one command does outside this computer that cannot be taken back; empty when nothing known."""
    prog = cmd.prog.removesuffix(".exe").removesuffix(".cmd")
    argv = cmd.argv
    if not argv or not REHEARSALS.isdisjoint(argv) and prog not in SQL_CLIENTS | {"docker"}:
        return ""
    if CODE_RUNNERS.match(prog) and argv[1:2] == ["-m"] and len(argv) > 2:
        prog, argv = argv[2], argv[2:]
    words = " ".join(word for word in argv[1:] if not word.startswith("-"))
    shifted = " ".join(word for word in after_options(argv) if not word.startswith("-"))
    for pattern, reason in RULES.get(SAME.get(prog, prog), ()):
        if re.search(pattern, words) or re.search(pattern, shifted):
            return reason
    if prog == "aws" and "--delete" in argv and " sync " in f" {words} ":
        return "deletes in S3"
    if prog == "vercel" and ("--prod" in argv or not words):
        return "deploys to Vercel"
    if prog in ("docker", "podman") and "build" in words and "--push" in argv:
        return "publishes an image"
    if prog == "kubectl" and value_of(argv, ("--replicas",)) == "0":
        return "stops a service in a cluster"
    if prog == "gh" and words.startswith("api") and value_of(argv, ("-X", "--method")).upper() == "DELETE":
        return "deletes on GitHub"
    if http_delete(prog, argv):
        return "sends a DELETE request"
    if prog == "git":
        return git_push(cmd)
    if prog in SQL_CLIENTS:
        return sql_client(prog, cmd)
    if prog == "ssh" and REMOTE.search(" ".join(argv[2:] + cmd.heredocs)):
        return "deletes on another computer"
    if prog == "rsync" and any(w.startswith("--del") for w in argv) and re.match(r"[\w.@-]+:", argv[-1]):
        return "deletes on another computer"
    if prog in MAILERS:
        return "sends mail"
    if CODE_RUNNERS.match(prog) and IN_CODE.search(" ".join([*argv[1:], *cmd.heredocs])):
        return "sends a DELETE request"
    return own_store(prog, argv, words)


def own_store(prog: str, argv: list[str], words: str) -> str:
    named = prog == "nonslop" or any(os.path.basename(word) in ("nonslop", "undo_cli.py") for word in argv[1:3])
    if named and re.search(r"(\bundo |undo_cli\.py )(approve|clean)\b", f"undo {words}" if "undo_cli.py" in words else words):
        return "is yours to decide: it approves a held request or deletes undo history"
    home = undo_client.state_home()
    if any(os.path.expanduser(word).startswith(home) for word in argv[1:]):
        return "touches the undo history itself"
    return ""


def tool_outside(name: str) -> str:
    """The same for an MCP tool, by its name: that is all a stranger's tool says about itself."""
    action = name.split("__")[-1]
    parts = {part.lower() for part in re.findall(r"[A-Z]?[a-z]+|[A-Z]+", action)}
    found = sorted(parts & TOOL_VERBS)
    return f"asks {name.split('__')[1]} to {found[0]}" if found and name.count("__") >= 2 else ""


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
    if tool == "PowerShell" and IN_CODE.search(command):
        return command, "sends a DELETE request"
    try:
        simples = shellcmd.commands(command, time.monotonic() + READ_SECONDS)[0]
    except (shellcmd.OutOfTime, ValueError, RecursionError):
        return (command, UNREAD_REASON) if UNREAD.search(command) else None
    reasons = list(dict.fromkeys(filter(None, map(simple_outside, simples))))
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
