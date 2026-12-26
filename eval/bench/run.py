#!/usr/bin/env python3
"""Run Claude Code setups side by side on SlopCodeBench. See README.md."""

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ARMS = ("plain", "nonslop", "ponytail", "caveman", "md-handover", "rules-only", "style-only")
PLUGINS = ("nonslop", "ponytail", "caveman")
MARKERS = ("slopcode", "slop-code", "slop_code", "scbench", "scb-problems", "2603.24755")
SLACK = 1e-9  # USD; float sums of costs and shares are not exact
SESSION_BUDGET = "the session budget (--max-session-usd)"


def load_arm(arm, arms_dir=HERE / "arms"):
    return json.loads((arms_dir / f"{arm}.json").read_text())


def check(arms_dir=HERE / "arms", image_dir=HERE / "image"):
    """Return what would make the comparison unfair or incomplete."""
    problems, shared = [], {}
    for arm in ARMS:
        try:
            config = load_arm(arm, arms_dir)
            binary = config["agent"].pop("binary")
        except (OSError, ValueError, KeyError) as error:
            problems.append(f"{arm}: missing or unreadable config ({error})")
            continue
        if binary != f"/opt/setup/claude-arm {arm}":
            problems.append(f"{arm}: binary is {binary!r}")
        shared[arm] = config
        # A retry is another full session whose cost replaces the one recorded before it.
        if config["agent"].get("cost_limits", {}).get("max_retries") != 0:
            problems.append(f"{arm}: cost_limits.max_retries must be 0")
    if shared:
        first, expected = next(iter(shared.items()))
        for arm, config in shared.items():
            keys = {*config, *expected, *config["agent"], *expected["agent"]} - {"agent"}
            different = sorted(
                key for key in keys
                if (config.get(key), config["agent"].get(key))
                != (expected.get(key), expected["agent"].get(key))
            )
            if different:
                problems.append(f"{arm} differs from {first} in: {', '.join(different)}")
    problems += [f"{arm}.json: not a known arm" for arm in
                 sorted({p.stem for p in arms_dir.glob("*.json")} - set(ARMS))]
    problems += mentions(image_dir)
    return problems


def mentions(root):
    """Files the agent can see must not tell it that it is being measured."""
    return [
        f"{path}: mentions the benchmark ({marker})"
        for path in sorted(root.rglob("*")) if path.is_file()
        for marker in MARKERS if marker in path.read_text(errors="ignore").lower()
    ]


def sh(*command, **kwargs):
    print("+", " ".join(str(part) for part in command), flush=True)
    subprocess.run([str(part) for part in command], check=True, **kwargs)


def clone(work, name, pin):
    target = work / name
    if not target.exists():
        sh("git", "clone", "-q", pin["repo"], target)
    sh("git", "-C", target, "checkout", "-q", pin["commit"])
    return target


def export(source, ref, target, subdir=""):
    """Copy a committed tree, so uncommitted files never reach an image."""
    command = ["git", "-C", str(source), "archive", ref] + ([subdir] if subdir else [])
    data = subprocess.run(command, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(target, filter="data")


def rules_only(config):
    """hooks.json cut down to what injects the rules, so no hook denies or blocks anything.

    session_start.py also runs after tools and prompts, to repeat the rules where
    SessionStart did not reach. Those entries go too: the arm runs no tool hook.
    So does --resume, which only records where the session started for the slop check.
    """
    kept = {}
    for event in ("SessionStart", "SubagentStart"):
        entries = []
        for entry in config["hooks"].get(event, []):
            hooks = [h for h in entry["hooks"] if "/scripts/session_start.py" in h.get("command", "")
                     and "--resume" not in h["command"]]
            if hooks:
                entries.append({**entry, "hooks": hooks})
        if entries:
            kept[event] = entries
    if "SessionStart" not in kept:
        sys.exit("plugin/hooks/hooks.json runs no scripts/session_start.py at SessionStart: "
                 "the rules-only arm would be plain")
    return {"hooks": kept}


def add_rules_only(plugins):
    """Derive the rules-only plugin from the exported nonslop one, so both are one commit."""
    shutil.copytree(plugins / "nonslop", plugins / "rules-only")
    path = plugins / "rules-only" / "hooks" / "hooks.json"
    path.write_text(json.dumps(rules_only(json.loads(path.read_text())), indent=2) + "\n")


def style_block(rules):
    """core.md from its `**Style**` line to the next bold heading or the end."""
    found = re.search(r"^\*\*Style\*\*\n.*?(?=^\*\*[^*\n]+\*\*$|\Z)", rules, re.MULTILINE | re.DOTALL)
    if not found:
        sys.exit("plugin/rules/core.md has no **Style** block: the style-only arm would have no text")
    return found[0].rstrip() + "\n"


def add_style_only(plugins):
    """A plugin that only prints the exported nonslop's Style block, so both are one commit."""
    block = style_block((plugins / "nonslop" / "rules" / "core.md").read_text(encoding="utf-8"))
    # `cat` needs neither python packages nor a project config.
    hook = {"type": "command", "command": 'cat "${CLAUDE_PLUGIN_ROOT}"/style.md', "timeout": 10}
    hooks = {"SessionStart": [{"matcher": "startup|clear|compact", "hooks": [hook]}]}
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": "style-only", "version": "1.0.0"}) + "\n",
        "hooks/hooks.json": json.dumps({"hooks": hooks}, indent=2) + "\n",
        "style.md": block,
    }
    for name, text in files.items():
        path = plugins / "style-only" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def agent_image(version):
    return f"slop-code:claude_code-{version}-python3.12"


def setup(work, nonslop_ref):
    pins = json.loads((HERE / "pins.json").read_text())
    work.mkdir(parents=True, exist_ok=True)
    clones = {name: clone(work, name, pins[name])
              for name in ("runner", "problems", "ponytail", "caveman")}
    context = work / "context"
    if context.exists():
        shutil.rmtree(context)
    plugins = context / "plugins"
    commit = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", f"{nonslop_ref or pins['nonslop']['ref']}^{{commit}}"],
        check=True, capture_output=True, text=True).stdout.strip()
    export(REPO, commit, plugins / "_repo", "plugin")
    (plugins / "_repo" / "plugin").rename(plugins / "nonslop")
    (plugins / "_repo").rmdir()
    add_rules_only(plugins)
    add_style_only(plugins)
    for name in ("ponytail", "caveman"):
        export(clones[name], pins[name]["commit"], plugins / name)
    shutil.copytree(HERE / "image", context / "setup", ignore=shutil.ignore_patterns("Dockerfile"))
    found = mentions(context)
    if found:
        sys.exit("\n".join(found))

    config = load_arm("plain")
    if config["agent"]["version"] != pins["claude_code"]:
        sys.exit("arms/*.json and pins.json name different Claude Code versions")
    (work / "agent.json").write_text(json.dumps(config["agent"]))
    runner = clones["runner"]
    sh("uv", "sync", "-q", cwd=runner)
    cli = runner / ".venv" / "bin" / "slop-code"
    sh(cli, "docker", "build-base", HERE / "environment.json", cwd=runner)
    image = agent_image(pins["claude_code"])
    # The runner keeps an image it finds under this tag, and the overlay below would
    # stack on the previous one. It may not exist yet.
    subprocess.run(["docker", "rmi", image], capture_output=True)
    sh(cli, "docker", "build-agent", work / "agent.json", HERE / "environment.json", cwd=runner)
    sh("docker", "build", "--build-arg", f"AGENT_IMAGE={image}", "-t", image,
       "--label", f"nonslop.commit={commit}",
       "-f", HERE / "image" / "Dockerfile", context)


def image_commit(image):
    """The nonslop commit the image was built with."""
    result = subprocess.run(
        ["docker", "image", "inspect", "-f", '{{index .Config.Labels "nonslop.commit"}}', image],
        capture_output=True, text=True)
    commit = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch("[0-9a-f]{40}", commit):
        sys.exit(f"{image}: no nonslop commit recorded, run --setup")
    return commit


def check_commit(out, commit):
    """Results of two nonslop commits must not end up in one table."""
    for attempt in sorted(out.glob("*/*/attempt-*")):
        record = attempt.parent / "nonslop_commit"
        found = record.read_text().strip() if record.exists() else "an unrecorded commit"
        if found != commit:
            sys.exit(f"{attempt.parent}: results from nonslop {found}, the image has {commit}: "
                     "use another --out")


def transcript_cost(directory, price):
    """USD for the token usage in a checkpoint's session transcripts, None if they hold none.

    The stream is no substitute: its output token counts are placeholders.
    """
    used = {}
    for path in sorted((directory / "agent" / "workspace" / "projects").rglob("*.jsonl")):
        for line in path.read_text(errors="ignore").splitlines():
            try:
                entry = json.loads(line)
                if entry["type"] == "assistant":
                    # A message takes several lines; the last has the final counts.
                    used[entry["message"]["id"]] = entry["message"]["usage"]
            except (ValueError, KeyError, TypeError):
                continue  # a session that was killed can leave half a line
    input_price, output_price, read_price, write_price = price
    total = 0
    for usage in used.values():
        hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        total += ((usage.get("input_tokens") or 0) * input_price
                  + (usage.get("output_tokens") or 0) * output_price
                  + (usage.get("cache_read_input_tokens") or 0) * read_price
                  + ((usage.get("cache_creation_input_tokens") or 0) - hour) * write_price
                  + hour * 2 * input_price)
    return total / 1_000_000 or None


def checkpoint_cost(directory, price):
    """USD spent on one started checkpoint. Exits rather than guess."""
    stream = directory / "agent" / "stdout.jsonl"
    recorded = None
    try:
        recorded = json.loads((directory / "inference_result.json").read_text())["usage"]["cost"]
    except (OSError, ValueError, KeyError):
        pass
    # Without Claude Code's own total, the runner's figure is only its sum over the stream.
    reported = stream.exists() and '"total_cost_usd"' in stream.read_text(errors="ignore")
    transcript = transcript_cost(directory, price)
    # A total can predate the end of a session that went on working and was killed, so
    # the higher figure counts.
    cost = None
    if transcript is not None or (reported and recorded is not None):
        cost = max(recorded or 0, transcript or 0)
    if cost is None:
        sys.exit(f"spend unknown for {directory}: no cost from Claude Code and no token usage "
                 "in a session transcript. Stopping. Look up the spend in the Anthropic console, "
                 "move that attempt directory out of the results and lower --max-cost-usd by "
                 "the amount.")
    return cost


def spent(out, price, arm="*"):
    """Total cost in USD of every checkpoint started under out, finished or not."""
    return sum(checkpoint_cost(path, price)
               for path in sorted(out.glob(f"{arm}/*/attempt-*/*/checkpoint_*")) if path.is_dir())


def leaked(directory, key):
    """The first file under directory that holds the API key, or None."""
    needle = key.encode()
    for path in sorted(directory.rglob("*")):
        if path.is_file() and not path.is_symlink() and needle in path.read_bytes():
            return path
    return None


def run_all(arms, problems, out, max_cost, session_usd, price, run_pair, key=None):
    """Run every (problem, arm) pair not finished yet, within max_cost.

    Each arm has an equal share of max_cost. A pair is started only when a full
    session budget is left for it. run_pair(arm, problem, directory, limit) gets
    the runner's cap (0: none) and returns True when the problem finished, False
    when it failed and None when that cap cut it short.
    """
    failed, session_usd = [], session_usd or 0
    for problem in problems:
        for arm in arms:
            directory = out / arm / problem
            if (directory / "done").exists():
                print(f"{arm} {problem}: finished earlier, skipped")
                continue
            # Read even without a cap: an unknown spend stops the grid.
            total, limit = spent(out, price), 0
            if max_cost is not None:
                left = min(max_cost / len(arms) - spent(out, price, arm), max_cost - total)
                if left <= SLACK or left < session_usd - SLACK:
                    print(f"{arm} {problem}: not started, {max(left, 0):.4f} USD left of the cost cap "
                          f"for this arm, a session may spend {session_usd}")
                    continue
                # The runner starts another checkpoint while it is below its cap, so the
                # cap leaves room for that session. It reads 0 as "no limit".
                limit = max(left - session_usd, SLACK)
            directory.mkdir(parents=True, exist_ok=True)
            try:
                finished = run_pair(arm, problem, directory, limit)
                if finished:
                    (directory / "done").touch()
                elif finished is False:
                    print(f"{arm} {problem}: failed, not marked done")
                    failed.append((arm, problem))
                else:
                    print(f"{arm} {problem}: cut short by the cost cap, not marked done")
            finally:
                # The agent holds the key in its environment and can print it.
                if key and (found := leaked(directory, key)):
                    sys.exit(f"the API key is in {found}: remove it before sharing the results, "
                             "and rotate the key")
    return failed


def write_model(runner, name, price):
    keys = ("input", "output", "cache_read", "cache_write")
    model = {
        "internal_name": name,
        "provider": "anthropic",
        "pricing": dict(zip(keys, price)),
        "thinking_style": "effort",
        "agent_specific": {"claude_code": {"endpoint": "anthropic"}},
    }
    # JSON is valid YAML, which is what the runner reads.
    (runner / "configs" / "models" / f"{name}.yaml").write_text(json.dumps(model, indent=2) + "\n")


def runner_call(work, arm, problem, directory, limit, session_usd=None, base_url=None):
    """One problem for one arm through the pinned runner."""
    config = load_arm(arm)
    # The runner's own cap: it stops before the next checkpoint once reached.
    config["agent"]["cost_limits"]["net_cost_limit"] = limit
    if session_usd is not None:
        # Claude Code's own cap on one session.
        config["agent"]["extra_args"] = ["--max-budget-usd", str(session_usd)]
    attempt = f"attempt-{len(list(directory.glob('attempt-*'))) + 1}"
    environment = json.loads((HERE / "environment.json").read_text())
    config.update(environment=environment, problems=[problem],
                  save_dir=str(directory), save_template=attempt)
    command = [str(work / "runner" / ".venv" / "bin" / "slop-code"), "run",
               "--no-live-progress", "--config", str(directory / f"{attempt}.json")]
    env = dict(os.environ, SCBENCH_PROBLEMS_PATH=str(work / "problems"),
               SCBENCH_HOME=str(work / "scbench"))
    if base_url:
        # Never send a real credential to the stub, or anywhere else from a dry run.
        for name in ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
            env.pop(name, None)
        env["ANTHROPIC_API_KEY"] = "stub-not-a-key"
        config["agent"]["base_url"] = base_url
        environment["docker"]["network"] = "host"  # so the container reaches the stub
    (directory / f"{attempt}.json").write_text(json.dumps(config, indent=2) + "\n")
    with (directory / f"{attempt}.log").open("w") as log:
        code = subprocess.run(command, cwd=work / "runner", env=env, stdout=log,
                              stderr=subprocess.STDOUT).returncode
    print(f"{arm} {problem}: runner exit {code}, log {directory / attempt}.log", flush=True)
    results = list((directory / attempt).glob("*/run_info.yaml"))
    if code != 0 or not results:
        return False
    stopped = ended_early(results[0].parent)
    if stopped:
        print(f"{arm} {problem}: a session was ended by {' and '.join(stopped)}")
    # Not left to the runner's state: it can report "completed" for such a session.
    if SESSION_BUDGET in stopped:
        return False
    return outcome(results[0])


def ended_early(attempt):
    """Which limits cut a session of this attempt short."""
    found = []
    for checkpoint in sorted(attempt.glob("checkpoint_*")):
        stream = checkpoint / "agent" / "stdout.jsonl"
        if stream.exists() and '"subtype":"error_max_budget_usd"' in stream.read_text(errors="ignore"):
            found.append(SESSION_BUDGET)
        result = checkpoint / "inference_result.json"
        if result.exists() and "Claude Code process timed out" in result.read_text():
            found.append("the time limit")
    return found


def outcome(run_info):
    """True, False or None for run_all, from the summary the runner saved."""
    text = run_info.read_text()
    found = re.search(r"^  state: (\w+)$", text, re.MULTILINE)
    state = found[1] if found else "unknown"
    if state == "completed":
        return True
    if state == "hit_rate_limited":
        # The runner reports this even when the last checkpoint is the one that crossed the cap.
        return None if re.search(r"^    \S+: skipped$", text, re.MULTILINE) else True
    checkpoints = sorted(run_info.parent.glob("checkpoint_*/inference_result.json"),
                         key=lambda path: path.stat().st_mtime)
    usage = json.loads(checkpoints[-1].read_text())["usage"] if checkpoints else {}
    # A limit is hit after the model has answered. No tokens at all means a bad key or
    # an outage, and every later run would fail the same way.
    if not sum(usage.get("net_tokens", {}).values()):
        sys.exit(f"{run_info.parent}: state {state} and nothing came back from the model "
                 "(bad key or outage?), stopping")
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="only verify that the arms match")
    parser.add_argument("--setup", action="store_true", help="clone the pins and build the image")
    parser.add_argument("--nonslop-ref", help="git ref of this repository to test")
    parser.add_argument("--work", type=Path, default=REPO / ".claude" / "tmp" / "bench")
    parser.add_argument("--out", type=Path, help="results directory (default: <work>/results)")
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--problems", help="comma-separated problem names")
    parser.add_argument("--max-cost-usd", type=float,
                        help="cap on the recorded cost, split evenly over the arms")
    parser.add_argument("--max-session-usd", type=float,
                        help="cap on one session, Claude Code's --max-budget-usd")
    parser.add_argument("--price", help="USD per million tokens: input,output,cache_read,cache_write")
    parser.add_argument("--stub", action="store_true", help="canned model answers, no API, no spend")
    args = parser.parse_args(argv)

    problems = check()
    if problems:
        sys.exit("\n".join(problems))
    if args.check:
        print(f"ok: {len(ARMS)} arms differ only in their setup")
        return
    work = args.work.resolve()
    if args.setup:
        setup(work, args.nonslop_ref)
        return
    arms = args.arms.split(",")
    if not set(arms) <= set(ARMS):
        parser.error(f"arms are: {', '.join(ARMS)}")
    if not args.problems:
        parser.error("--problems is required")
    for option, value in (("--max-cost-usd", args.max_cost_usd),
                          ("--max-session-usd", args.max_session_usd)):
        if value is not None and not value > 0:
            parser.error(f"{option} must be above 0")
    if (None not in (args.max_cost_usd, args.max_session_usd)
            and args.max_session_usd > args.max_cost_usd / len(arms) + SLACK):
        parser.error(f"--max-session-usd {args.max_session_usd} is above an arm's share of "
                     f"--max-cost-usd: {args.max_cost_usd / len(arms):.4f}")
    if not args.stub and not args.out:
        parser.error("pass --out for a paid run: the default directory is scratch")
    if not args.stub and None in (args.max_cost_usd, args.max_session_usd):
        parser.error("a paid run needs --max-cost-usd and --max-session-usd")
    out = (args.out or work / "results").resolve()
    model = load_arm(arms[0])["model"]["name"]
    if args.stub:
        price = [1.0, 1.0, 1.0, 1.0]
    else:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            parser.error("set ANTHROPIC_API_KEY, or pass --stub")
        if not args.price:
            parser.error(f"the runner has no price for {model}: pass --price")
        price = [float(part) for part in args.price.split(",")]
        if len(price) != 4:
            parser.error("--price takes four numbers")
    write_model(work / "runner", model, price)
    commit = image_commit(agent_image(load_arm(arms[0])["agent"]["version"]))
    check_commit(out, commit)

    def run_pair(arm, problem, directory, limit):
        (directory / "nonslop_commit").write_text(commit + "\n")
        if not args.stub:
            return runner_call(work, arm, problem, directory, limit, args.max_session_usd)
        from stub import Stub

        with Stub(entry_of(work / "problems" / problem)) as stub:
            return runner_call(work, arm, problem, directory, limit, args.max_session_usd, stub.url)

    key = None if args.stub else os.environ["ANTHROPIC_API_KEY"]
    failed = run_all(arms, args.problems.split(","), out, args.max_cost_usd, args.max_session_usd,
                     price, run_pair, key)
    print(f"recorded cost: {spent(out, price):.4f} USD")
    if failed:
        sys.exit(f"{len(failed)} run(s) failed")


def entry_of(problem):
    """The program name the problem's tests call, read from its config."""
    for line in (problem / "config.yaml").read_text().splitlines():
        if line.startswith("entry_file:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    sys.exit(f"{problem.name}: no entry_file")


if __name__ == "__main__":
    main()
