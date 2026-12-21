#!/usr/bin/env python3
"""Run Claude Code setups side by side on SlopCodeBench. See README.md."""

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ARMS = ("plain", "nonslop", "ponytail", "caveman", "md-handover")
PLUGINS = ("nonslop", "ponytail", "caveman")
MARKERS = ("slopcode", "slop-code", "slop_code", "scbench", "scb-problems", "2603.24755")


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
    export(REPO, nonslop_ref or pins["nonslop"]["ref"], plugins / "_repo", "plugin")
    (plugins / "_repo" / "plugin").rename(plugins / "nonslop")
    (plugins / "_repo").rmdir()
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
    sh(cli, "docker", "build-agent", work / "agent.json", HERE / "environment.json", cwd=runner)
    image = agent_image(pins["claude_code"])
    sh("docker", "build", "--build-arg", f"AGENT_IMAGE={image}", "-t", image,
       "-f", HERE / "image" / "Dockerfile", context)


def spent(out):
    """Total recorded cost in USD of every checkpoint under out, finished or not."""
    return sum(
        json.loads(path.read_text())["usage"]["cost"]
        for path in out.rglob("inference_result.json")
    )


def run_all(arms, problems, out, max_cost, run_pair):
    """Run every (problem, arm) pair not finished yet, until max_cost is spent.

    run_pair(arm, problem, directory, remaining) returns True when the runner
    saved a result, False when it saved none and None when the cap cut the
    problem short. Problems are the outer loop so a cap cuts all arms alike.
    """
    failed = []
    for problem in problems:
        for arm in arms:
            directory = out / arm / problem
            if (directory / "done").exists():
                print(f"{arm} {problem}: finished earlier, skipped")
                continue
            remaining = 0 if max_cost is None else max_cost - spent(out)
            if max_cost is not None and remaining <= 0:
                print(f"cost cap of {max_cost} USD reached ({spent(out):.2f} spent), stopping")
                return failed
            directory.mkdir(parents=True, exist_ok=True)
            finished = run_pair(arm, problem, directory, remaining)
            if finished:
                (directory / "done").touch()
            elif finished is False:
                print(f"{arm} {problem}: the runner saved no result, going on")
                failed.append((arm, problem))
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


def runner_call(work, arm, problem, directory, remaining, base_url=None):
    """One problem for one arm through the pinned runner."""
    config = load_arm(arm)
    # The runner's own cap: it stops before the next checkpoint once reached.
    config["agent"]["cost_limits"]["net_cost_limit"] = remaining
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
    results = list((directory / attempt).rglob("run_info.yaml"))
    print(f"{arm} {problem}: runner exit {code}, log {directory / attempt}.log", flush=True)
    if code != 0 or not results:
        return False
    # A problem the cap cut short is not finished: a later, higher cap runs it again.
    return None if "state: hit_rate_limited" in results[0].read_text() else True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="only verify that the arms match")
    parser.add_argument("--setup", action="store_true", help="clone the pins and build the image")
    parser.add_argument("--nonslop-ref", help="git ref of this repository to test")
    parser.add_argument("--work", type=Path, default=REPO / ".claude" / "tmp" / "bench")
    parser.add_argument("--out", type=Path, help="results directory (default: <work>/results)")
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--problems", help="comma-separated problem names")
    parser.add_argument("--max-cost-usd", type=float, help="stop once this much is recorded")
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
    if args.max_cost_usd is not None and args.max_cost_usd <= 0:
        parser.error("--max-cost-usd must be above 0")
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

    def run_pair(arm, problem, directory, remaining):
        if not args.stub:
            return runner_call(work, arm, problem, directory, remaining)
        from stub import Stub

        with Stub(entry_of(work / "problems" / problem)) as stub:
            return runner_call(work, arm, problem, directory, remaining, base_url=stub.url)

    failed = run_all(arms, args.problems.split(","), out, args.max_cost_usd, run_pair)
    print(f"recorded cost: {spent(out):.2f} USD")
    if failed:
        sys.exit(f"{len(failed)} run(s) saved no result")


def entry_of(problem):
    """The program name the problem's tests call, read from its config."""
    for line in (problem / "config.yaml").read_text().splitlines():
        if line.startswith("entry_file:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    sys.exit(f"{problem.name}: no entry_file")


if __name__ == "__main__":
    main()
