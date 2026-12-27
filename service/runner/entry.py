"""Runs inside the review container: `fetch` brings the commits, `engine` runs the engine on them.

The two are separate containers. `fetch` has a read token and network but runs nothing from the repository; `engine` runs
the repository's code and has neither. The worker hands over the first one's output as the second one's input.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

WORK = Path(os.environ.get("NONSLOP_WORK", "/work"))  # another place in the tests, which run this without Docker
TOOLS = Path(os.environ.get("NONSLOP_TOOLS", "/opt/nonslop/plugin/tools"))
MAX_OUTPUT = 8 * 1024 * 1024
RECHECK_SECONDS = 300
NOT_FOUND, TIMED_OUT = 127, 124


def engine_sandbox():
    """The engine's sandbox module, from where the image or a test keeps the engine."""
    sys.path.insert(0, str(TOOLS / "sandbox"))
    return import_module("sandbox")


def git(*args: str, cwd: Path, env: dict | None = None) -> str:
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.version=2", *args], cwd=cwd,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}, capture_output=True, text=True,
                          errors="replace")
    if done.returncode:
        raise SystemExit(f"git {args[0]}: {done.stderr.strip()[-1000:]}")
    return done.stdout


def fetch(job: dict) -> None:
    """Prints a tar of a bare repository that holds the pull request's commits down to its merge base."""
    repo = WORK / "bare"
    git("init", "--quiet", "--bare", str(repo), cwd=WORK)
    login = base64.b64encode(f"x-access-token:{job['token']}".encode()).decode()
    env = {"GIT_ALLOW_PROTOCOL": urlsplit(job["url"]).scheme, "GIT_CONFIG_COUNT": "2",
           "GIT_CONFIG_KEY_0": "http.extraHeader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}",
           "GIT_CONFIG_KEY_1": "http.followRedirects", "GIT_CONFIG_VALUE_1": "false"}
    git("fetch", "--quiet", "--no-tags", f"--depth={int(job['depth'])}", job["url"], job["head"], job["base"], cwd=repo,
        env=env)
    git("update-ref", "refs/heads/review-base", job["base"], cwd=repo)
    git("update-ref", "refs/heads/review-head", job["head"], cwd=repo)
    (repo / "FETCH_HEAD").unlink(missing_ok=True)
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        tar.add(repo, arcname=".")


def place(repo: Path, files: dict[str, str]) -> None:
    for path, body in files.items():
        target = repo / path
        if not target.parent.resolve().is_relative_to(repo.resolve()) or target.is_symlink():
            continue  # the pull request turned a folder into a link that leads out of the checkout
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")


def recheck(repo: Path, job: dict) -> dict[str, str]:
    """Runs the proofs of known bugs on the base, where they must pass, and on the head, which decides.

    A proof that cannot run, or that does not pass on the base any more, says nothing: `unknown`. The proof of a bug in new
    code never passed on the base, so there the head decides alone.
    """
    sandbox = engine_sandbox()

    codes: dict[str, list[int]] = {bug["id"]: [] for bug in job["bugs"]}
    for commit in (job["base"], job["head"]):
        for bug in job["bugs"]:
            # A copy for each run: the command may leave hooks and settings behind that git would obey next time.
            copy = WORK / "copy"
            git("clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo), str(copy), cwd=WORK)
            git("checkout", "--quiet", "--detach", commit, cwd=copy)
            try:
                place(copy, bug["proof"]["files"])
                done = sandbox.run(bug["proof"]["command"], copy, timeout=RECHECK_SECONDS,
                                   network="HTTPS_PROXY" in job["env"])
                code = TIMED_OUT if done.timed_out else done.code
            except sandbox.SandboxUnavailable as error:
                raise SystemExit(f"no sandbox inside the review container: {error}") from error
            except OSError:
                code = NOT_FOUND  # the proof's file cannot be written in this commit
            codes[bug["id"]].append(code)
            shutil.rmtree(copy)
    verdicts = {}
    new = {bug["id"] for bug in job["bugs"] if bug["proof"]["status"] == "new-code"}
    for bug_id, (base, head) in codes.items():
        if (base != 0 and bug_id not in new) or head in (NOT_FOUND, TIMED_OUT):
            verdicts[bug_id] = "unknown"
        else:
            verdicts[bug_id] = "open" if head else "fixed"
    return verdicts


def engine(job: dict) -> None:
    repo, home = WORK / "repo", WORK / "home"
    for folder in (repo, home, WORK / "tmp"):
        folder.mkdir()
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tar:
        tar.extractall(repo / ".git", filter="data")
    git("config", "core.bare", "false", cwd=repo)
    os.environ.update(job["env"], HOME=str(home), TMPDIR=str(WORK / "tmp"))
    answer = {"rechecks": recheck(repo, job) if job["bugs"] else {}, "findings": [], "exit": 0, "error": ""}
    if job["command"]:
        git("checkout", "--quiet", "--detach", job["head"], cwd=repo)
        with (WORK / "out").open("w+b") as out, (WORK / "err").open("w+b") as err:
            answer["exit"] = subprocess.run([*job["command"], f"{job['base']}..{job['head']}"], cwd=repo, stdout=out,
                                            stderr=err, stdin=subprocess.DEVNULL).returncode
            out.seek(0)
            err.seek(max(0, err.seek(0, 2) - 2000))
            raw = out.read(MAX_OUTPUT + 1)
            answer["error"] = err.read().decode(errors="replace")
        try:
            answer["findings"] = json.loads(raw)
        except ValueError:
            answer["findings"] = None
    json.dump(answer, sys.stdout)


def probe(_job: dict) -> None:
    """Whether the engine's sandbox works in this container; the worker's `doctor` asks."""
    sandbox = engine_sandbox()

    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        done = sandbox.run(["true"], Path(folder))
    json.dump({"code": done.code, "backend": done.backend}, sys.stdout)


if __name__ == "__main__":
    task = json.loads(sys.stdin.buffer.readline())
    {"fetch": fetch, "engine": engine, "probe": probe}[sys.argv[1]](task)
