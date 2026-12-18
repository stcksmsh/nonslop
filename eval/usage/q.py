"""The queries behind eval/usage/REPORT.md. Read-only: reads hook logs, slice records and Claude Code
transcripts on this machine and writes nothing.

  python3 eval/usage/q.py <query> <project>        project: nonslop | aegis | kabl | overgrown

  stats     `nonslop stats --json`, summarised (whole history; not cut at UNTIL)
  hooks     hook calls per event, p50/p95/max ms (slopstop hit logs, nonslop logs, Stop summaries)
  stopwall  Stop-hook time per slice branch (slop-stop + done-check logs)
  rules     findings per rule: surviving hit logs, and every Stop block and PreToolUse denial in the
            transcripts with what followed it
  stops     Stop exits with code 2, chains, advisory-only stops and the tokens spent after them
  denials   every PreToolUse denial in the transcripts, with the command and what the agent did next
  slices    slice records: dispatched, verified, reviewed, rounds, released, blocked, re-dispatched
  tokens    tokens per role and per slice
  c2 | c8   the checks behind claims C2 and C8 (C6 is in `stops`)
  split     guard denials, done-check failure kinds and slop-stop decisions per version (merge dates)
  ui        merged PRs touching the project's UI paths, with their slice records (cut at UI_UNTIL)

Where the data lives comes from the environment, not from this file:
  Q_REPOS   directory that holds the project checkouts side by side (default: the directory that holds
            this checkout of nonslop)
  Q_CLAUDE  Claude Code config directories whose projects/ hold the transcripts, joined with the path
            separator (default: $CLAUDE_CONFIG_DIR, else .claude in the home directory)

Only data stamped up to UNTIL is counted, so a rerun gives the same numbers while the logs grow.
Hook-log lines from sessions whose id is not a UUID (test runs write `t`, `probe`, `rv`) are dropped.
"""

import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

GITHUB = Path(os.environ.get("Q_REPOS") or Path(__file__).resolve().parents[3])
HOMES = tuple(Path(d).expanduser() for d in (os.environ.get("Q_CLAUDE") or os.environ.get("CLAUDE_CONFIG_DIR")
                                              or "~/.claude").split(os.pathsep) if d)
RELEASES = (("2026-11-22T23:33:00+01:00", "0.1.4"), ("2026-11-23T11:53:00+01:00", "0.2.0"),
            ("2026-12-03T10:21:00+01:00", "0.2.4"), ("2026-12-03T16:09:00+01:00", "0.2.7"))
UNTIL = datetime.fromisoformat("2026-12-05T13:30:00+01:00").timestamp()
UI_UNTIL = datetime.fromisoformat("2026-12-06T12:00:00+01:00").timestamp()
# Owner-approved UI paths (2026-12-06): GitHub repo and a pattern over changed file paths.
UI = {"overgrown": ("stcksmsh/overgrown", re.compile(r"app/src/main/kotlin/com/kostavukicevic/plants/ui/|"
                                                     r"app/src/main/res/(values|drawable)[^/]*/")),
      "aegis": ("stcksmsh/aegis", re.compile(r"apps/ui/frontend/")),
      "kabl": ("stcksmsh/kabl", re.compile(r"crates/ui/src/"))}
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TOKENS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SAYS_WRONG = re.compile(
    r"false[ -]positive|finding is wrong|findings are wrong|is wrong:|misfire|not slop|by design|"
    r"intentional|pre-existing|not introduced by|unrelated to (this|my)|not (from|in) (this|my) (change|diff|slice)",
    re.IGNORECASE)
SECRETISH = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|"
                       r"(?i:(token|secret|password|api[_-]?key)\s*[=:]\s*)\S+)")
PRE_RULES = (("lint/CI/hook gate", "gate-tampered"), ("lint settings in", "gate-tampered"),
             ("protected gate file", "gate-tampered"), ("bypassing git hooks", "gate-bypass"),
             ("adding a suppression", "suppression-added"), ("removes test assertions", "test-weakened"),
             ("removes or renames a test", "test-removed"), ("not proven ready to merge", "merge-guard"),
             ("gh pr merge", "merge-guard"), ("subagents never merge", "merge-guard"),
             ("nothing is pushed to it directly", "destructive-git"), ("writes to the default branch", "destructive-git"))


# ---------------------------------------------------------------------------------------- reading

def epoch(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            pass
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            pass
    return 0.0


def jsonl(path: Path) -> list[dict]:
    out = []
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    out.append(record)
    except OSError:
        pass
    return out


def day(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def pct(values: list, q: float) -> int:
    """Nearest rank, the way `nonslop stats` computes it."""
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * q))] if values else 0


def spread(values: list) -> str:
    return f"n {len(values)}  p50 {pct(values, 0.5)}  p95 {pct(values, 0.95)}  max {max(values, default=0)}"


def redact(text: str) -> str:
    return SECRETISH.sub("<redacted>", text)


def root(project: str) -> Path:
    return GITHUB / ("Overgrown" if project == "overgrown" else project)


def hit_logs(project: str) -> list[tuple[str, Path]]:
    git_dir = root(project) / ".git"
    return [("main", git_dir / "slopstop" / "hits.jsonl"),
            *((path.parent.parent.name, path) for path in sorted(git_dir.glob("worktrees/*/slopstop/hits.jsonl")))]


def hits(project: str) -> list[dict]:
    out = []
    for source, path in hit_logs(project):
        for record in jsonl(path):
            if UUID.match(str(record.get("session"))) and epoch(record.get("ts")) <= UNTIL:
                out.append({**record, "_src": source})
    return out


def hook_log(project: str, name: str) -> list[dict]:
    out = []
    for record in jsonl(root(project) / ".claude" / "tmp" / "nonslop" / f"{name}.jsonl"):
        session = record.get("session") or (record.get("input") or {}).get("session_id")
        if UUID.match(str(session)) and epoch(record.get("ts")) <= UNTIL:
            out.append(record)
    return out


def slice_records(project: str) -> list[dict]:
    directory = root(project) / ".claude" / "tmp" / "nonslop" / "slices"
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            records.append(json.loads(path.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return [r for r in records if r.get("branch")]


# ------------------------------------------------------------------------------------ transcripts

def transcript_files(project: str) -> list[tuple[Path, dict]]:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root(project)))
    out = []
    for home in HOMES:
        projects = home / "projects"
        if not projects.is_dir():
            continue
        for directory in sorted(projects.iterdir()):
            if not (directory.name == slug or directory.name.startswith(slug + "-")):
                continue
            out += [(path, {}) for path in sorted(directory.glob("*.jsonl"))]
            for path in sorted(directory.glob("*/subagents/agent-*.jsonl")):
                meta_path = path.with_name(path.name.removesuffix(".jsonl") + ".meta.json")
                try:
                    meta = json.loads(meta_path.read_text())
                except (OSError, json.JSONDecodeError):
                    meta = {}
                out.append((path, {"agentType": "?", **meta}))
    return out


def role_of(meta: dict) -> str:
    kind = meta.get("agentType")
    if kind is None:
        return "main"
    if kind.endswith("builder"):
        return "builder"
    if kind.endswith("reviewer"):
        return "reviewer"
    return "other-subagent"


def text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(text_of(item.get("text") if item.get("type") == "text" else item.get("content"))
                         for item in content if isinstance(item, dict))
    return ""


class Transcript:
    """One session or subagent transcript reduced to the events the queries need, in file order."""

    def __init__(self, path: Path, meta: dict, seen: set):
        self.path, self.meta, self.role = path, meta, role_of(meta)
        self.agent = path.name.removeprefix("agent-").removesuffix(".jsonl") if meta else ""
        self.session = path.parent.parent.name if meta else path.stem
        self.events: list[tuple] = []
        self.prompt = ""
        uses: dict[str, tuple] = {}
        for record in jsonl(path):
            kind, stamp = record.get("type"), epoch(record.get("timestamp"))
            if stamp > UNTIL or kind == "api-request-blob":
                continue
            message = record.get("message") if isinstance(record.get("message"), dict) else {}
            if kind == "assistant":
                usage = message.get("usage")
                ident = str(message.get("id") or record.get("uuid") or "")
                fresh = isinstance(usage, dict) and ident and ident not in seen
                if fresh:
                    seen.add(ident)
                for item in message.get("content") or []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "tool_use":
                        uses[item.get("id")] = (item.get("name"), item.get("input") or {}, stamp)
                        self.events.append(("use", stamp, item.get("name"), item.get("input") or {}))
                    elif item.get("type") == "text":
                        self.events.append(("say", stamp, item.get("text") or ""))
                if fresh:
                    self.events.append(("usage", stamp, {f: usage.get(f) or 0 for f in TOKENS}))
            elif kind == "user":
                content = message.get("content")
                body = text_of(content)
                if record.get("isMeta") and body.startswith("Stop hook feedback:"):
                    self.events.append(("feedback", stamp, body))
                elif isinstance(content, list) and any(isinstance(i, dict) and i.get("type") == "tool_result"
                                                       for i in content):
                    for item in content:
                        if isinstance(item, dict) and item.get("type") == "tool_result":
                            name, args, started = uses.get(item.get("tool_use_id"), ("?", {}, stamp))
                            self.events.append(("result", stamp, name, args, started, text_of(item.get("content")),
                                                bool(item.get("is_error"))))
                elif not record.get("isMeta") and body.strip():
                    if not self.prompt:
                        self.prompt = body
                    self.events.append(("prompt", stamp, body))
            elif kind == "system" and record.get("subtype") == "stop_hook_summary":
                durations = [h.get("durationMs") for h in record.get("hookInfos") or [] if h.get("durationMs")]
                self.events.append(("stopsum", stamp, durations, bool(record.get("hookErrors"))))
            elif kind == "attachment" and isinstance(record.get("attachment"), dict):
                attachment = record["attachment"]
                if attachment.get("type") == "hook_system_message":
                    body = str(attachment.get("content"))
                    if "could not clear these" in body:
                        self.events.append(("release", stamp, "slopstop", body))
                    elif "recorded as released" in body:
                        self.events.append(("release", stamp, "done-check", body))
                elif attachment.get("type") == "hook_cancelled" or attachment.get("timedOut"):
                    self.events.append(("cancelled", stamp, attachment.get("hookEvent"),
                                        attachment.get("durationMs"), attachment.get("timedOut")))

    def branch_hint(self) -> str:
        return str(self.meta.get("description", ""))


def transcripts(project: str) -> list[Transcript]:
    seen: set = set()
    return [Transcript(path, meta, seen) for path, meta in transcript_files(project)]


def stop_events(t: Transcript) -> list[dict]:
    """Group the Stop hook feedback of one stop (one message per hook that exited 2) into one event,
    and attach what the agent did until its next stop, its next prompt or the end."""
    out: list[dict] = []
    current = None
    for index, event in enumerate(t.events):
        if event[0] == "feedback":
            if current is None or current["closed"]:
                current = {"ts": event[1], "texts": [], "start": index, "closed": False}
                out.append(current)
            current["texts"].append(event[2])
        elif current is not None and event[0] in ("use", "say", "usage"):
            current["closed"] = True
    for number, stop in enumerate(out):
        end = out[number + 1]["start"] if number + 1 < len(out) else len(t.events)
        body = stop["start"] + len(stop["texts"])
        end = next((i for i in range(body, end) if t.events[i][0] in ("prompt", "stopsum")), end)
        after = t.events[body:end]
        text = "\n".join(stop["texts"])
        stop["slopstop"] = "slopstop:" in text
        stop["slop_blocking"] = "blocking issue(s)" in text
        stop["done_check"] = "done-check" in text
        stop["advisory_only"] = stop["slopstop"] and not stop["slop_blocking"] and not stop["done_check"]
        stop["findings"] = re.findall(r"^\s+(\S+?):(\d+)\s+\[([^\]]+)\](\s+\(advisory\))?\s*(.*)$", text, re.MULTILINE)
        stop["failures"] = re.findall(r"^\s+- (.+)$", text, re.MULTILINE) if stop["done_check"] else []
        stop["usage"] = Counter()
        stop["requests"] = 0
        for event in after:
            if event[0] == "usage":
                stop["usage"].update(event[2])
                stop["requests"] += 1
        stop["edits"] = sum(1 for e in after if e[0] == "use" and (e[2] in EDIT_TOOLS or (
            e[2] == "Bash" and re.search(r"sed -i|git rm|git restore|git checkout -- ", str(e[3].get("command"))))))
        stop["said"] = " ".join(e[2] for e in after if e[0] == "say")
        stop["released"] = [e[2] for e in t.events[stop["start"]:end + 1] if e[0] == "release"]
    return out


def outcome(stop: dict) -> str:
    if stop["released"]:
        return "released"
    if stop["edits"]:
        return "code change"
    if SAYS_WRONG.search(stop["said"]):
        return "said wrong/intentional"
    return "no change"


def denials(t: Transcript) -> list[dict]:
    out = []
    for index, event in enumerate(t.events):
        # the whole tool result is the denial; a result that merely prints denial text (a grep of old logs) is not one
        if event[0] != "result" or not event[5].startswith("PreToolUse:") or "hook error" not in event[5][:40]:
            continue
        _, stamp, name, args, started, body, _ = event
        reason = body.split("hook error:", 1)[-1].strip()
        later = [e for e in t.events[index + 1:] if e[0] == "use"][:3]
        out.append({"ts": stamp, "ms": int((stamp - started) * 1000), "tool": name,
                    "input": redact(str(args.get("command") or args.get("file_path") or args.get("pattern") or "")),
                    "reason": redact(reason.splitlines()[0] if reason else ""),
                    "source": "slopstop" if reason.startswith("slopstop") else "nonslop",
                    "next": [f"{e[2]}: {redact(str(e[3].get('command') or e[3].get('file_path') or ''))[:160]}"
                             for e in later]})
    return out


def guard_rule(project: str, transcript: Transcript, denial: dict, guard: list[dict]) -> str:
    for needle, rule in PRE_RULES:
        if needle in denial["reason"]:
            return rule
    near = [g for g in guard if g.get("session") == transcript.session and g.get("agent", "") == transcript.agent
            and abs(epoch(g["ts"]) - denial["ts"]) <= 5]
    return near[0]["rule"] if near else "unmatched"


# ------------------------------------------------------------------------------------------ queries

def q_stats(project: str) -> None:
    result = subprocess.run(["nonslop", "stats", "--json"], cwd=root(project), capture_output=True, text=True,
                            check=False)
    data = json.loads(result.stdout)
    rules = data["gates"]["rules"]
    print("gate findings (all rules):", sum(sum(c.values()) for c in rules.values()), "in", len(rules), "rules")
    for event, row in sorted(data["gates"]["hooks"].items()):
        print(f"hook {event}: calls {row['calls']} p50 {row['p50_ms']} p95 {row['p95_ms']} {row['decisions']}")
    for name, counts in data["hook_logs"].items():
        print(f"log {name}: {counts}")
    totals = Counter()
    for row in data["tokens_by_branch"].values():
        totals.update({k: row[k] for k in ("requests", "subagent_requests", *TOKENS)})
    print("tokens (all branches):", dict(totals), "branches", len(data["tokens_by_branch"]))
    print("slices:", len(data["slices"]), dict(Counter(r["status"] for r in data["slices"].values())))


def q_hooks(project: str) -> None:
    timed = defaultdict(list)
    for record in hits(project):
        if record.get("rule") is None and isinstance(record.get("ms"), int):
            timed[(record["event"], record["_src"] == "main")].append(record["ms"])
    for (event, main), values in sorted(timed.items()):
        print(f"slopstop {event:4} ({'main checkout' if main else 'surviving worktrees'}): {spread(values)} ms")
    for name in ("slop-stop", "done-check"):
        records = hook_log(project, name)
        for skipped in (False, True):
            values = [r["ms"] for r in records if isinstance(r.get("ms"), int) and (r.get("decision") == "skip") == skipped]
            print(f"{name:10} {'skip' if skipped else 'ran '}: {spread(values)} ms")
    walls = [max(e[2]) for t in transcripts(project) for e in t.events if e[0] == "stopsum" and e[2]]
    print(f"Stop wall per stop (transcript stop_hook_summary, slowest hook): {spread(walls)} ms")
    print("guard.py: no timing is logged (guard.jsonl has no ms field)")


def q_stopwall(project: str) -> None:
    per = defaultdict(lambda: {"slop": [], "done": []})
    for name, key in (("slop-stop", "slop"), ("done-check", "done")):
        for record in hook_log(project, name):
            if record.get("decision") != "skip" and record.get("branch") and isinstance(record.get("ms"), int):
                per[record["branch"]][key].append(record["ms"])
    rows = []
    for branch, row in per.items():
        rows.append((sum(row["slop"]) + sum(row["done"]), branch, len(row["slop"]), sum(row["slop"]),
                     len(row["done"]), sum(row["done"]), max(row["slop"] + row["done"])))
    rows.sort(reverse=True)
    print("branch | slop-stop calls | slop-stop s | done-check calls | done-check s | slowest call s")
    for total, branch, ns, ss, nd, sd, slowest in rows:
        print(f"{branch} | {ns} | {ss / 1000:.1f} | {nd} | {sd / 1000:.1f} | {slowest / 1000:.1f}")
    totals = [r[0] / 1000 for r in rows]
    if totals:
        print(f"slices {len(rows)}  hook seconds per slice: p50 {pct(totals, 0.5):.1f}  p95 {pct(totals, 0.95):.1f}"
              f"  max {max(totals):.1f}  sum {sum(totals):.0f}")


def q_rules(project: str) -> None:
    print("## surviving hit logs (rule: event:decision)")
    counts = defaultdict(Counter)
    for record in hits(project):
        if record.get("rule"):
            counts[record["rule"]][f"{record['event']}:{record['decision']}:{record.get('severity')}"] += 1
    for rule, row in sorted(counts.items()):
        print(f"  {rule}: {dict(row)}")
    print("## Stop blocks in transcripts (rule: blocking/advisory occurrences; outcome of the stop)")
    table = defaultdict(Counter)
    for t in transcripts(project):
        for stop in stop_events(t):
            result = outcome(stop)
            for rule, advisory in {(f[2], bool(f[3])) for f in stop["findings"]}:
                table[rule]["advisory" if advisory else "blocking"] += 1
                table[rule][result] += 1
            for failure in stop["failures"]:
                kind = "done-check: " + re.sub(r"[`'][^`']*[`']|\d+", "_", failure)[:60]
                table[kind]["blocking"] += 1
                table[kind][result] += 1
    for rule, row in sorted(table.items(), key=lambda item: (-sum(item[1].values()), item[0])):
        print(f"  {rule}: {dict(row)}")
    print("## PreToolUse denials in transcripts (rule: count)")
    guard = hook_log(project, "guard") + hook_log(project, "merge-guard")
    pre = Counter(guard_rule(project, t, d, guard) for t in transcripts(project) for d in denials(t))
    print(" ", dict(pre))


def q_stops(project: str) -> None:
    rows = []
    for t in transcripts(project):
        for stop in stop_events(t):
            rows.append((t, stop))
    kinds = Counter()
    tokens = defaultdict(Counter)
    requests = Counter()
    edits = Counter()
    for t, stop in rows:
        kind = ("advisory-only" if stop["advisory_only"] else "slopstop blocking" if stop["slop_blocking"]
                else "done-check only" if not stop["slopstop"] else "slopstop advisory + done-check")
        kinds[(t.role, kind)] += 1
        tokens[kind].update(stop["usage"])
        requests[kind] += stop["requests"]
        edits[kind] += bool(stop["edits"])
    print("Stop exit 2 (transcripts; one event = one stop where at least one hook exited 2):", len(rows))
    for (role, kind), n in sorted(kinds.items()):
        print(f"  {role:15} {kind:32} {n}")
    for kind, usage in tokens.items():
        n = sum(v for (r, k), v in kinds.items() if k == kind)
        print(f"  after {kind}: stops {n}, followed by an edit {edits[kind]}, requests {requests[kind]}, "
              f"output {usage['output_tokens']}, input+cache write {usage['input_tokens'] + usage['cache_creation_input_tokens']}, "
              f"cache read {usage['cache_read_input_tokens']}")
    chains = Counter()
    run = 0
    for t in transcripts(project):
        run = 0
        for event in t.events:
            if event[0] == "feedback":
                run += 1
            elif event[0] in ("prompt", "stopsum") and run:
                chains[run] += 1
                run = 0
        if run:
            chains[run] += 1
    print("  feedback messages per turn (a turn's run of Stop blocks; one message per blocking hook):",
          dict(sorted(chains.items())))
    blocks = [r for r in hook_log(project, "slop-stop") if r.get("decision") == "block"]
    fails = [r for r in hook_log(project, "done-check") if r.get("decision") == "fail"]
    print(f"  logs: slop-stop block {len(blocks)}, done-check fail {len(fails)}, "
          f"done-check released {sum(r.get('decision') == 'released' for r in hook_log(project, 'done-check'))}")
    delivered = Counter()
    by_session = defaultdict(list)
    for t in transcripts(project):
        by_session[t.session].append(t)
    for name, record in [("slop-stop block", r) for r in blocks] + [("done-check fail", r) for r in fails]:
        stamp, near = epoch(record["ts"]), by_session.get(record["session"], [])
        if not near:
            delivered[(name, "no transcript")] += 1
            continue
        fed = any(e[0] == "feedback" and stamp - 5 <= e[1] <= stamp + 60 for t in near for e in t.events)
        handed = any(e[0] == "use" and e[2] == "SubagentHandback" and stamp - 120 <= e[1] <= stamp + 5
                     for t in near for e in t.events)
        delivered[(name, "feedback in transcript" if fed else "after SubagentHandback, no feedback" if handed
                   else "no feedback")] += 1
    print("  logged blocks vs transcripts (feedback within 60 s; SubagentHandback within 120 s before):",
          dict(sorted(delivered.items())))
    surviving = defaultdict(list)
    for record in hits(project):
        if record.get("event") == "stop":
            surviving[(record["_src"], record["session"], record["ts"])].append(record)
    advisory = [k for k, group in surviving.items() if any(r.get("decision") == "block" and r.get("rule") is None
                                                            for r in group)
                and all(r.get("severity") == "warn" for r in group if r.get("rule"))]
    blocked = [k for k, group in surviving.items() if any(r.get("decision") == "block" and r.get("rule") is None
                                                           for r in group)]
    print(f"  surviving hit logs: stop exit 2 {len(blocked)}, of them advisory-only {len(advisory)}")


def q_denials(project: str) -> None:
    guard = hook_log(project, "guard") + hook_log(project, "merge-guard")
    for t in transcripts(project):
        for d in denials(t):
            rule = guard_rule(project, t, d, guard)
            print(f"{day(d['ts'])} | {t.role} {t.agent or t.session[:8]} | {d['source']}:{rule} | {d['ms']} ms | "
                  f"{d['tool']}: {d['input'][:220]!r}\n    reason: {d['reason'][:200]}\n    next: {d['next']}")
    logged = Counter(r["rule"] for r in hook_log(project, "guard"))
    print("guard.jsonl denials (real sessions):", dict(logged),
          " merge-guard.jsonl:", dict(Counter(r["decision"] for r in hook_log(project, "merge-guard"))))


def q_slices(project: str) -> None:
    records = slice_records(project)
    if not records:
        print("no slice records")
        return
    reviews = [len(r.get("reviews") or []) for r in records]
    verify = Counter("none" if not r.get("verify") else "ok" if r["verify"].get("ok") else "failed" for r in records)
    released = {r["branch"] for r in hook_log(project, "done-check") if r.get("decision") == "released"}
    print(f"records {len(records)}  status {dict(Counter(r.get('status') for r in records))}")
    print(f"dispatches {sum(r.get('dispatches', 0) for r in records)}  re-dispatched (dispatches>1) "
          f"{sum(r.get('dispatches', 0) > 1 for r in records)}  no dispatch count {sum('dispatches' not in r for r in records)}")
    print(f"last verify {dict(verify)}")
    print(f"reviewed {sum(n > 0 for n in reviews)}  review rounds total {sum(reviews)}  max {max(reviews)}  "
          f"distribution {dict(sorted(Counter(reviews).items()))}")
    print(f"must-fix verdicts {sum(1 for r in records for v in r.get('reviews') or [] if v.get('verdict') != 'clean')}")
    print(f"blocked (record has `blocked`) {sum(bool(r.get('blocked')) for r in records)}")
    print(f"released by done-check (done-check.jsonl, distinct branches) {len(released)}; "
          f"records with slop_released {sum(bool(r.get('slop_released')) for r in records)}")


def slice_of(t: Transcript, branches: set, agent_branch: dict) -> str:
    if t.agent in agent_branch:
        return agent_branch[t.agent]
    named = {b for b in branches if b in t.prompt}
    return named.pop() if len(named) == 1 else ""


def q_tokens(project: str) -> None:
    done = hook_log(project, "done-check")
    agent_branch = {}
    for agent, rows in defaultdict(list, {a: [r["branch"] for r in done if r.get("agent") == a and r.get("branch")]
                                          for a in {r.get("agent") for r in done if r.get("agent")}}).items():
        if rows:
            agent_branch[agent] = Counter(rows).most_common(1)[0][0]
    branches = {r["branch"] for r in slice_records(project)} | set(agent_branch.values())
    roles = defaultdict(Counter)
    slices = defaultdict(Counter)
    agents = defaultdict(set)
    for t in transcripts(project):
        usage = Counter()
        for event in t.events:
            if event[0] == "usage":
                usage.update(event[2])
                usage["requests"] += 1
        roles[t.role].update(usage)
        roles[t.role]["transcripts"] += 1
        if t.role in ("builder", "reviewer"):
            branch = slice_of(t, branches, agent_branch) or "(unmapped)"
            for field, value in usage.items():
                slices[branch][f"{t.role} {field}"] += value
            agents[(branch, t.role)].add(t.agent)
    print("role | transcripts | requests | output | input | cache write | cache read")
    for role, row in sorted(roles.items()):
        print(f"{role} | {row['transcripts']} | {row['requests']} | {row['output_tokens']} | {row['input_tokens']} | "
              f"{row['cache_creation_input_tokens']} | {row['cache_read_input_tokens']}")
    print("slice | builders | builder output | builder all | reviewers | reviewer output | reviewer all")
    totals = []
    for branch, row in sorted(slices.items(), key=lambda item: -item[1]["builder output_tokens"]):
        b_all = sum(row[f"builder {f}"] for f in TOKENS)
        r_all = sum(row[f"reviewer {f}"] for f in TOKENS)
        if branch != "(unmapped)":
            totals.append(row["builder output_tokens"] + row["reviewer output_tokens"])
        print(f"{branch} | {len(agents[(branch, 'builder')])} | {row['builder output_tokens']} | {b_all} | "
              f"{len(agents[(branch, 'reviewer')])} | {row['reviewer output_tokens']} | {r_all}")
    if totals:
        print(f"mapped slices {len(totals)}: output tokens (builder+reviewer) per slice p50 {pct(totals, 0.5)} "
              f"p95 {pct(totals, 0.95)} max {max(totals)}")


def q_c2(project: str) -> None:
    for event in ("pre", "post", "stop"):
        values = [r["ms"] for r in hits(project) if r.get("event") == event and r.get("rule") is None
                  and isinstance(r.get("ms"), int)]
        print(f"slopstop {event}: max {max(values, default=0)} ms over {len(values)} calls; "
              f">=30 s: {sum(v >= 30000 for v in values)}")
    print("guard-timeout denials, real sessions:",
          sum(r.get("rule") == "guard-timeout" for r in hook_log(project, "guard")))
    gaps = defaultdict(list)
    denied = []
    cancelled = []
    for t in transcripts(project):
        for event in t.events:
            if event[0] == "result":
                gap = int((event[1] - event[4]) * 1000)
                if event[5].startswith("PreToolUse:") and "hook error" in event[5][:40]:
                    denied.append(gap)
                else:
                    gaps[event[2]].append(gap)
            elif event[0] == "cancelled" and event[2] == "PreToolUse":
                cancelled.append(event)
    print("denied calls, tool_use -> denial (all PreToolUse hooks + permission check):", spread(denied), "ms")
    for tool in ("Read", "Grep", "Edit", "Write", "Bash"):
        values = gaps.get(tool, [])
        print(f"{tool}: tool_use -> result (upper bound on PreToolUse time): {spread(values)} ms; "
              f">=60 s {sum(v >= 60000 for v in values)}")
    print("PreToolUse hook_cancelled / timedOut attachments:", len(cancelled))


def q_c8(project: str) -> None:
    git_dir = root(project) / ".git"
    surviving = {}
    for directory in sorted(git_dir.glob("worktrees/*")):
        head = (directory / "HEAD").read_text().strip() if (directory / "HEAD").is_file() else ""
        surviving[head.removeprefix("ref: refs/heads/")] = (directory / "slopstop" / "hits.jsonl").is_file()
    branches = {r["branch"] for r in slice_records(project)}
    branches |= {r["branch"] for r in hook_log(project, "slop-stop") if r.get("decision") != "skip" and r.get("branch")
                 and r["branch"] != "main" and r["branch"] != "master"}
    kept = sorted(b for b in branches if surviving.get(b))
    print(f"worktree git dirs {len(surviving)}, with hits.jsonl {sum(surviving.values())}")
    print(f"slice branches (records + slop-stop log) {len(branches)}; with a surviving hits.jsonl {len(kept)}; "
          f"without {len(branches) - len(kept)}")
    print("slice branches with a surviving log:", kept)
    blocks = [r for r in hook_log(project, "slop-stop") if r.get("decision") == "block"]
    print(f"slop-stop blocks {len(blocks)}; on branches without a surviving hits.jsonl "
          f"{sum(not surviving.get(r.get('branch')) for r in blocks)}")
    released = list(git_dir.glob("slopstop/released.json")) + list(git_dir.glob("worktrees/*/slopstop/released.json"))
    print("released.json files on disk:", [str(p) for p in released])
    print("slice records with slop_released:", sum(bool(r.get("slop_released")) for r in slice_records(project)))
    releases = Counter(e[2] for t in transcripts(project) for e in t.events if e[0] == "release")
    print("releases announced in transcripts:", dict(releases))


def q_split(project: str) -> None:
    """Log decisions split at the merge dates of the versions that changed them."""
    cuts = [(epoch(ts), name) for ts, name in RELEASES]

    def era(record: dict) -> str:
        ts = epoch(record.get("ts"))
        return next((name for cut, name in reversed(cuts) if ts >= cut), "before 0.1.4")

    guard = Counter((era(r), r.get("rule")) for r in hook_log(project, "guard") if r.get("decision") == "deny")
    print("guard denials (era, rule):", dict(sorted(guard.items())))
    kinds = Counter()
    for record in hook_log(project, "done-check"):
        if record.get("decision") == "fail":
            for failure in record.get("failures") or []:
                kinds[(era(record), re.sub(r"`[^`]*`|\d+|\s\(.*", "_", failure)[:45])] += 1
    print("done-check failure kinds (era, kind):")
    for key, count in sorted(kinds.items()):
        print(f"  {key[0]:<12} {count:>4}  {key[1]}")
    stop = Counter((era(r), r.get("decision")) for r in hook_log(project, "slop-stop"))
    print("slop-stop decisions (era, decision):", dict(sorted(stop.items())))


def gh(*args: str) -> str:
    result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if result.returncode:
        sys.exit(f"gh {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def q_ui(project: str) -> None:
    """Merged PRs touching the owner-approved UI paths, joined with slice records by branch."""
    if project not in UI:
        sys.exit(f"no UI paths for {project}: {', '.join(UI)}")
    repo, pattern = UI[project]
    listed = json.loads(gh("pr", "list", "-R", repo, "--state", "merged", "--limit", "1000",
                           "--json", "number,headRefName,mergedAt,files"))
    prs = sorted((p for p in listed if epoch(p["mergedAt"]) <= UI_UNTIL), key=lambda p: (p["mergedAt"], p["number"]))
    records = defaultdict(list)
    for record in slice_records(project):
        if epoch(record.get("created")) <= UI_UNTIL:
            records[record["branch"]].append(record)
    # The range starts at the first slice record; a project without records starts at its first claude/ PR.
    start = min((epoch(r["created"]) for group in records.values() for r in group),
                default=min((epoch(p["mergedAt"]) for p in prs if p["headRefName"].startswith("claude/")),
                            default=UI_UNTIL))
    prs = [p for p in prs if epoch(p["mergedAt"]) >= start]
    refetched = []
    for pr in prs:
        paths = [f["path"] for f in pr["files"]]
        # `gh pr list` stops at 100 files per PR; the files endpoint pages through all of them.
        if len(paths) >= 100:
            paths = gh("api", "--paginate", "--jq", ".[].filename",
                       f"repos/{repo}/pulls/{pr['number']}/files?per_page=100").split()
            refetched.append(pr["number"])
        pr["ui"] = any(pattern.match(path) for path in paths)
    ui = [p for p in prs if p["ui"]]
    print(f"range {day(start)} .. {day(UI_UNTIL)}  merged PRs {len(prs)}  "
          f"file lists re-read past 100 files {refetched or 'none'}")
    print(f"UI PRs {len(ui)}  with slice record {sum(p['headRefName'] in records for p in ui)}  "
          f"no record {sum(p['headRefName'] not in records for p in ui)}")
    # A branch can hold several records (a re-created slice) and several PRs; reviews are summed over its records.
    print(f"branches with more than one record {sum(len(records[p['headRefName']]) > 1 for p in ui)}  "
          f"UI PRs sharing a branch {len(ui) - len({p['headRefName'] for p in ui})}")
    rounds = must_fix = 0
    for pr in ui:
        group = records.get(pr["headRefName"], [])
        reviews = [v for r in group for v in r.get("reviews") or [] if epoch(v.get("ts")) <= UI_UNTIL]
        fixes = sum(v.get("verdict") == "must-fix" for v in reviews)
        rounds += len(reviews)
        must_fix += fixes
        note = f"reviews {len(reviews)} must-fix {fixes}" if group else "no record"
        print(f"  #{pr['number']:<4} {pr['mergedAt'][:10]}  {pr['headRefName']:<40} {note}")
    print(f"review rounds {rounds}  must-fix verdicts {must_fix}  "
          "(records do not tell capture reviews from code reviews)")
    print("PRs:", " ".join(str(p["number"]) for p in ui))


QUERIES = {"stats": q_stats, "hooks": q_hooks, "stopwall": q_stopwall, "rules": q_rules, "stops": q_stops,
           "denials": q_denials, "slices": q_slices, "tokens": q_tokens, "c2": q_c2, "c8": q_c8, "split": q_split,
           "ui": q_ui}

if __name__ == "__main__":
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(__doc__)
        sys.exit(0)
    if len(sys.argv) != 3 or sys.argv[1] not in QUERIES or sys.argv[2] not in ("nonslop", "aegis", "kabl", "overgrown"):
        sys.exit(__doc__)
    QUERIES[sys.argv[1]](sys.argv[2])
