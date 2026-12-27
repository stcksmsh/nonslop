"""Runs one review in containers of its own. The worker holds the secrets; what the containers get is listed here.

Two containers per review. The first fetches the commits with a read token and runs nothing from the repository. The
second runs the engine and the repository's code. It has no token, no mount, and a network of its own on which only the
relay to the model gateway answers, and the package proxy when the account allows downloads.
"""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config, ConfigProblem

IMAGE = "nonslop-runner"
PACKAGES_ADDRESS = "packages:8788"  # both as service/compose.yaml names them
LABEL = "nonslop.job"
BEAT = 15
FETCH_SECONDS = 600
MAX_ANSWER = 12 * 1024 * 1024
RUN_AS_ROOT = ("--user", "0:0", *(word for name in ("SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL")
                                  for word in ("--cap-add", name)))
UNITS = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}
DOCKER_FAILED, KILLED = 125, 137


class RunFailed(Exception):
    """Why there is no result, in words for the pull request; `detail` is for the operator only."""

    def __init__(self, reason: str, detail: str = "", retry: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.detail, self.retry = reason, detail, retry


class Stopped(Exception):
    """The job was cancelled or belongs to another worker now."""


@dataclass
class Outcome:
    findings: Any
    verdicts: dict[str, str]
    seconds: float


def size(text: str) -> int:
    number, unit = text[:-1], text[-1:].lower()
    if unit not in UNITS or not number.isdecimal():
        raise ConfigProblem(f"{text!r} is not a size such as 4g")
    return int(number) * UNITS[unit]


class Runner:
    def __init__(self, config: Config) -> None:
        self.config, self.disk = config, size(config.job_disk)
        # Repositories pass through here on their way into a review, too big for a /tmp that is kept in memory.
        self.spools = config.data / "work"
        # Docker's client does not hand its environment to the container, but it needs none of the worker's secrets.
        self.env = {name: value for name, value in os.environ.items()
                    if name in ("PATH", "HOME") or name.startswith("DOCKER_")}

    def docker(self, *words: str, timeout: float = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([*shlex.split(self.config.docker), *words], env=self.env, capture_output=True,
                                  text=True, errors="replace", timeout=timeout)
        except FileNotFoundError as error:
            raise RunFailed("The review could not start.", f"no program {self.config.docker!r}", retry=True) from error
        except subprocess.TimeoutExpired as error:
            raise RunFailed("The review could not start.", f"docker {words[0]} did not answer", retry=True) from error

    def must(self, *words: str) -> str:
        done = self.docker(*words)
        if done.returncode:
            raise RunFailed("The review could not start.", f"docker {words[0]}: {done.stderr.strip()[-400:]}", retry=True)
        return done.stdout

    def words(self, name: str, label: str, network: str, extra: tuple[str, ...], mode: str) -> list[str]:
        config = self.config
        return [*shlex.split(config.docker), "run", "--rm", "--interactive", "--init", "--name", name,
                "--label", f"{LABEL}={label}", "--network", network, "--read-only",
                "--tmpfs", "/tmp:nosuid,nodev,size=1g", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "2048", "--memory", config.job_memory, "--memory-swap", config.job_memory,
                "--cpus", config.job_cpus, "--log-driver", "none", "--pull", "never",
                *(("--runtime", config.runtime) if config.runtime else ()), *extra, IMAGE, mode]

    def engine_words(self) -> tuple[str, ...]:
        """The engine is root in its container, so that its sandbox can run the repository's code as somebody else."""
        folder = f"exec,nosuid,nodev,size={self.config.job_disk}"
        return *RUN_AS_ROOT, "--tmpfs", f"/work:{folder},mode=0700", "--tmpfs", f"/nonslop-box:{folder}"

    def container(self, name: str, words: list[str], task: Path, out, limit: int, seconds: float,
                  alive: Callable[[], bool]) -> str:
        """Feeds `task` to a container and collects its output in `out`; returns the end of what it wrote as errors."""
        started, beaten = time.monotonic(), time.monotonic()
        with task.open("rb") as given, tempfile.TemporaryFile(dir=task.parent) as errors:
            try:
                running = subprocess.Popen(words, env=self.env, stdin=given, stdout=out, stderr=errors)
            except OSError as error:
                raise RunFailed("The review could not start.", str(error), retry=True) from error
            stop: Exception | None = None
            try:
                while running.poll() is None and stop is None:
                    time.sleep(0.2)
                    now = time.monotonic()
                    if now - started > seconds:
                        stop = RunFailed(f"The review took longer than {round(seconds / 60)} minutes.")
                    elif os.fstat(out.fileno()).st_size > limit or os.fstat(errors.fileno()).st_size > MAX_ANSWER:
                        stop = RunFailed("The repository or its output is larger than this service allows.")
                    elif now - beaten > BEAT:
                        beaten = now
                        if not alive():
                            stop = Stopped()
            finally:
                if running.poll() is None:
                    self.docker("kill", name)
                    try:
                        running.wait(30)
                    except subprocess.TimeoutExpired:
                        running.kill()
                        running.wait()
            errors.seek(max(0, errors.seek(0, 2) - 2000))
            tail = errors.read().decode(errors="replace").strip()
        if stop:
            raise stop
        if running.returncode == KILLED:
            raise RunFailed(f"The review ran out of memory ({self.config.job_memory}).", tail)
        if running.returncode:
            raise RunFailed("The review could not run.", tail, retry=running.returncode == DOCKER_FAILED)
        return tail

    def fetch(self, name: str, label: str, source: dict, task: Path, spool, alive: Callable[[], bool]) -> None:
        home = f"/work:nosuid,nodev,size={self.config.job_disk},uid=10001,gid=10001,mode=0700"
        words = self.words(name, label, self.config.fetch_network, ("--user", "10001:10001", "--tmpfs", home), "fetch")
        task.write_text(json.dumps(source) + "\n", encoding="utf-8")
        try:
            self.container(name, words, task, spool, self.disk, FETCH_SECONDS, alive)
        except RunFailed as failed:
            detail = failed.detail.replace(source["token"], "***")
            raise RunFailed("The commits could not be fetched from GitHub.", detail or failed.reason, retry=True) from failed

    def network(self, name: str, label: str, packages: bool) -> None:
        """A closed network for one review: no way out, not even to the host, and no other review on it."""
        self.must("network", "create", "--internal", "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                  "--label", f"{LABEL}={label}", name)
        doors = [("relay", self.config.relay), *([("packages", self.config.packages)] if packages else [])]
        for alias, door in doors:
            self.must("network", "connect", "--alias", alias, name, door)

    def remove_network(self, name: str) -> None:
        for door in filter(None, (self.config.relay, self.config.packages)):
            self.docker("network", "disconnect", "--force", name, door)
        self.docker("network", "rm", name)

    def run(self, job: dict, source: dict, bugs: list[dict], command: list[str], env: dict[str, str], packages: bool,
            alive: Callable[[], bool]) -> Outcome:
        """`source` says what to fetch (url, token, head, base, depth); an empty `command` only runs the bugs' proofs."""
        name, started = f"nonslop-{job['id'].replace('_', '-')}-{job['attempts']}", time.monotonic()
        label = f"{self.config.relay}/{job['id']}.{job['attempts']}"
        packages = packages and bool(self.config.packages)
        if packages:
            env = {**env, "HTTPS_PROXY": f"http://{PACKAGES_ADDRESS}", "NO_PROXY": "relay,localhost,127.0.0.1"}
        self.spools.mkdir(exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix=f"{job['id']}.{job['attempts']}-", dir=self.spools) as folder:
            spool, answer = Path(folder, "spool"), Path(folder, "answer")
            with spool.open("wb") as file:
                file.write(json.dumps({"head": source["head"], "base": source["base"], "bugs": bugs, "command": command,
                                       "env": env}).encode() + b"\n")
                file.flush()
                self.fetch(f"{name}-fetch", label, source, Path(folder, "task"), file, alive)
            try:
                self.network(name, label, packages)
                with answer.open("wb") as file:
                    self.container(name, self.words(name, label, name, self.engine_words(), "engine"), spool, file,
                                   MAX_ANSWER, self.config.job_timeout, alive)
            finally:
                self.remove_network(name)
            return self.outcome(answer.read_bytes(), time.monotonic() - started)

    def outcome(self, raw: bytes, seconds: float) -> Outcome:
        """The container ran the pull request's code, so even the frame around the findings is checked."""
        try:
            got = json.loads(raw)
            findings, code, error, verdicts = got["findings"], got["exit"], str(got["error"]), dict(got["rechecks"])
        except (ValueError, KeyError, TypeError) as error:
            raise RunFailed("The review ended without a result.", raw[-400:].decode(errors="replace")) from error
        listed = findings.get("findings") if isinstance(findings, dict) else findings
        stopped = isinstance(findings, dict) and findings.get("complete") is False
        # The engine exits with 1 for findings, for a review it could not finish, and for a failure.
        if findings is None or (code != 0 and not listed and not stopped):
            raise RunFailed("The review ended without a result.", f"exit code {code}: {error[-400:]}")
        return Outcome(findings, {str(bug): str(verdict) for bug, verdict in verdicts.items()}, seconds)

    def sweep(self, running: Callable[[], set[str]]) -> int:
        """Removes what a stopped worker left behind; `running` gives `<job>.<attempt>` of what still has a worker.

        It is asked last, so a review that starts meanwhile is not taken for a leftover. The relay's name is part of the
        label because a second installation may share this Docker host.
        """
        spools = list(self.spools.glob("*"))
        shown = f'{{{{.Name}}}} {{{{.Label "{LABEL}"}}}}'
        found = [(kind, *line.partition(" ")[::2]) for kind, words in (
            ("container", ("ps", "--all", "--format", shown.replace(".Name", ".Names"))),
            ("network", ("network", "ls", "--format", shown)))
            for line in self.docker(*words, "--filter", f"label={LABEL}").stdout.splitlines()]
        alive, mine, removed = running(), f"{self.config.relay}/", 0
        for kind, name, label in found:
            if label.startswith(mine) and label.removeprefix(mine) not in alive:
                self.docker("rm", "--force", name) if kind == "container" else self.remove_network(name)
                removed += 1
        for spool in spools:  # a customer's code, on a disk that outlives the worker
            if spool.name.rpartition("-")[0] not in alive:
                shutil.rmtree(spool, ignore_errors=True)
                removed += 1
        return removed

    def problems(self) -> list[str]:
        """What keeps reviews from running on this host, for `doctor` and the worker's start."""
        if not self.config.relay:
            return ["NONSLOP_RELAY is not set: reviews could not reach the model"]
        try:
            self.must("version", "--format", "{{.Server.Version}}")
            for kind, name in (("image", IMAGE), ("container", self.config.relay),
                               ("container", self.config.packages)):
                if name:
                    self.must(kind, "inspect", "--format", "{{.Id}}", name)
            with tempfile.TemporaryDirectory(prefix="nonslop-") as folder:
                task, answer = Path(folder, "task"), Path(folder, "answer")
                task.write_text("{}\n", encoding="utf-8")
                name = f"nonslop-probe-{os.getpid()}"
                with answer.open("wb") as file:
                    self.container(name, self.words(name, "probe", "none", self.engine_words(), "probe"), task, file,
                                   MAX_ANSWER, 120, lambda: True)
                if json.loads(answer.read_bytes())["code"] != 0:
                    return ["the sandbox inside the review container does not work"]
        except RunFailed as failed:
            return [failed.detail or failed.reason]
        except ValueError:
            return ["the review container gave no answer"]
        return []
