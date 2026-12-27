"""Runs recorded checks in throwaway copies of a project: python3 keep_replay.py JOB.json prints a packed result a line.

Every check starts from the same files: it runs in a copy, what it changed is read, and the copy is put back.
Used as a module for checks that may run on this machine, and as a script inside the sandbox for all others, so this
file and the two it uses (keep_marks, keep_python) are standard library only and import nothing else of nonslop.
"""
import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import zlib
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from datetime import UTC, date, datetime
from pathlib import Path
from queue import Empty, SimpleQueue

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from keep_marks import CRASH, judge, marked, plain_errors, pretty_json, without_tokens  # noqa: E402

NO_SERVER = "say how the server starts, on the port in $PORT: `nonslop keep learn --serve COMMAND`"
TEXT_LIMIT = 64_000  # longer output is compared by its hash
FILE_LIMIT = 16_000
RUNAWAY = 200_000_000  # a program that has printed this many bytes is stopped
REPLY_LIMIT = 20_000_000  # a reply is held in memory
LATE_REPLY = "no whole reply in time"
SECRET_SIZE = 6  # shorter values stand in too many places that are no secret
NOISE = ("__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store")
HOME_NOISE = (".cache", ".npm", ".config/go", ".config/configstore", ".node_repl_history", ".python_history",
              ".gitconfig")
# Where toolchains keep downloads and build results, by default below the home directory that a check does not see.
CACHES = {"GOCACHE": ".cache/go-build", "GOPATH": "go", "RUSTUP_HOME": ".rustup", "UV_CACHE_DIR": ".cache/uv",
          "PIP_CACHE_DIR": ".cache/pip", "DOTNET_CLI_HOME": ".dotnet-home", "VOLTA_HOME": ".volta",
          "PYENV_ROOT": ".pyenv", "RBENV_ROOT": ".rbenv", "DENO_DIR": ".cache/deno"}
# These folders hold the user's logins as well, so a check gets a folder of its own with links to the parts named here.
MIXED = {"CARGO_HOME": (".cargo", ("registry", "git", "bin")), "GRADLE_USER_HOME": (".gradle", ("caches", "wrapper")),
         "BUNDLE_USER_HOME": (".bundle", ("cache",)), "npm_config_cache": (".npm", ("_cacache",))}
FILES_PER_CHECK = 500  # about as long to copy as one check takes to run


class OutOfTime(Exception):
    """The time for the whole replay is over, so this check was not replayed."""


def timely(deadline: float) -> Callable[[str, str], object]:
    """A file copy for shutil.copytree that ends the whole copy at the deadline."""
    def copy(source: str, target: str) -> object:
        if time.monotonic() >= deadline:
            raise OutOfTime
        return shutil.copy2(source, target, follow_symlinks=False)
    return copy


def kill_marked(mark: str) -> None:
    """Kills every process that has `mark` in the environment it was started with. A program that the check started in
    a session of its own is in no group of ours, but it still has our environment."""
    while True:
        found = False
        for entry in Path("/proc").glob("[0-9]*"):  # nothing where there is no /proc
            try:
                handle = os.pidfd_open(int(entry.name))  # so that the number cannot come to mean another process
            except OSError:
                continue
            try:
                if mark.encode() in (entry / "environ").read_bytes().split(b"\0"):
                    signal.pidfd_send_signal(handle, signal.SIGKILL)
                    found = True
            except OSError:
                continue
            finally:
                os.close(handle)
        if not found:
            return
        time.sleep(0.002)


def whole_reply(connection: http.client.HTTPConnection, seconds: float, method: str, target: str, body: bytes | None,
                headers: dict[str, str]) -> tuple[http.client.HTTPResponse, bytes]:
    """Sends the request and reads all of the reply within `seconds`: the connection's own timeout is for each read,
    and a reply can trickle in for ever."""
    connection.connect()
    line, late = connection.sock, threading.Event()

    def hang_up() -> None:
        late.set()
        with contextlib.suppress(OSError):  # closed in this moment
            line.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(seconds, hang_up)
    timer.start()
    try:
        connection.request(method, target, body, headers)
        response = connection.getresponse()
        data = response.read(REPLY_LIMIT + 1)
    except (OSError, http.client.HTTPException) as error:
        if late.is_set():
            raise TimeoutError("timed out") from error
        raise
    finally:
        timer.cancel()
    if late.is_set():  # a reply that states no length looks complete when the line goes dead
        raise TimeoutError("timed out")
    return response, data


def digest_mark(data: bytes) -> str:
    return f"<<sha256 {hashlib.sha256(data).hexdigest()}>>"


def file_text(path: Path) -> str:
    """What a file holds, as a check records it: its text, or a hash when it is long or no text."""
    if path.is_symlink():
        return f"link to {os.readlink(path)}"
    data = path.read_bytes()
    if data.startswith(b"SQLite format 3\0"):
        return "<<any file>>"  # its bytes change with every page written; read it back through the program instead
    if len(data) > FILE_LIMIT or b"\0" in data:
        return digest_mark(data)
    try:
        return data.decode()
    except UnicodeDecodeError:
        return digest_mark(data)


def entry_points(project: Path) -> dict[str, list[str]]:
    """The commands an installed copy of the project would provide, and what runs each from these files."""
    found: dict[str, list[str]] = {}
    try:
        about = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
        for name, target in about.get("project", {}).get("scripts", {}).items():
            module, _, function = target.partition(":")
            code = (f"import sys; sys.argv[0] = {name!r}; from {module} import {function.split('.')[0]}; "
                    f"sys.exit({function}())")
            found[name] = ["python3", "-c", code]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        package = json.loads((project / "package.json").read_text(encoding="utf-8"))
        programs = package.get("bin", {})
        if isinstance(programs, str):
            programs = {package["name"].rsplit("/", 1)[-1]: programs}
        found |= {name: ["node", str(project / target)] for name, target in programs.items()}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass
    return {name: command for name, command in found.items() if "/" not in name}


def snapshot(top: Path, noise: tuple[str, ...]) -> dict[str, tuple | None]:
    """Every file below `top` with what tells whether it was written since, and every directory with None."""
    found: dict[str, tuple | None] = {}
    waiting = [""]
    while waiting:
        inside = waiting.pop()
        try:
            entries = list(os.scandir(top / inside))
        except (FileNotFoundError, PermissionError):
            continue
        for entry in entries:
            name = inside + entry.name
            if entry.name in NOISE or name in noise:
                continue
            if entry.is_dir(follow_symlinks=False):
                found[name] = None
                waiting.append(name + "/")
            else:
                stat = entry.stat(follow_symlinks=False)
                found[name] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
    return found


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def inside(top: Path, name: str) -> Path:
    """Where the check's file `name` goes below `top`; a record from elsewhere must not write outside it."""
    path = top / name
    if ".." in Path(name).parts or not path.parent.resolve().is_relative_to(top.resolve()):
        raise ValueError(f"{name} is not inside the project")
    return path


class Stage:
    """One copy of the project, with a home and a temporary directory of its own."""

    def __init__(self, top: Path, base: Path, settings: dict, deadline: float, copy: bool = True) -> None:
        """Without `copy` it works in `base` itself, for the build, whose results every copy needs."""
        self.base, self.settings, self.deadline = base, settings, deadline
        self.project, self.home, self.tmp = top / "project" if copy else base, top / "home", top / "tmp"
        if copy:
            shutil.copytree(base, self.project, symlinks=True, copy_function=timely(deadline))
        self.noise = tuple(settings.get("links", ()))
        for name, target in settings.get("links", {}).items():
            link = self.project / name
            if not os.path.lexists(link):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target)
        self.fresh()
        self.pristine = snapshot(self.project, self.noise)
        self.started: list[subprocess.Popen] = []
        self.port = 0
        self.programs = top / "programs"  # before the installed copy, which is the code of some earlier day
        self.programs.mkdir(parents=True, exist_ok=True)
        for name, command in entry_points(self.project).items():
            program = self.programs / name
            path = f'PYTHONPATH="${{PYTHONPATH:+$PYTHONPATH:}}"{shlex.quote(str(self.project))}'
            program.write_text(f'#!/bin/sh\n{path} exec {shlex.join(command)} "$@"\n', encoding="utf-8")
            program.chmod(0o755)
        self.caches = self.shared_caches(top / "caches")
        self.env = self.environment(0)
        values = {self.env[name] for name in settings.get("secrets", ())}
        for name in settings.get("secret_files", ()):
            if (path := self.project / name).is_file():
                for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
                    values |= {part.strip(" \t\r,;\"'") for part in (line, *re.split("[=:]", line, maxsplit=1)[1:])}
        self.secrets = sorted((one for one in values if len(one) >= SECRET_SIZE), key=len, reverse=True)

    def shared_caches(self, own: Path) -> dict[str, str]:
        real = Path(self.settings["home"])
        found = {name: str(real / place) for name, place in CACHES.items() if (real / place).is_dir()}
        for name, (place, parts) in MIXED.items():
            for part in parts:
                if (real / place / part).is_dir():
                    (own / place).mkdir(parents=True, exist_ok=True)
                    (own / place / part).symlink_to(real / place / part)
                    found[name] = str(own / place)
        return found

    def hidden(self, text: str) -> str:
        """`text` without the values that the user's environment and secret files gave to the program."""
        for secret in self.secrets:
            text = text.replace(secret, "<<secret>>")
        return without_tokens(text)

    def fresh(self) -> None:
        for place in (self.home, self.tmp):
            remove(place)
            place.mkdir(parents=True)

    def environment(self, seed: int) -> dict[str, str]:
        tools = [str(self.project / name) for name in (".venv/bin", "venv/bin", "node_modules/.bin")
                 if (self.project / name).is_dir()]
        env = {"PATH": os.pathsep.join([str(self.programs), *tools, self.settings["path"]]), "HOME": str(self.home),
               "TMPDIR": str(self.tmp), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC", "USER": "user",
               "LOGNAME": "user", "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "80", "LINES": "24",
               "PYTHONHASHSEED": str(seed), "PYTHONIOENCODING": "utf-8", "GOTELEMETRY": "off",
               "PYTHONDONTWRITEBYTECODE": "1", **self.caches}
        if (self.project / "src").is_dir() and not (self.project / "src" / "__init__.py").exists():
            env["PYTHONPATH"] = str(self.project / "src")
        return {**env, **self.settings.get("env", {})}

    def run_check(self, check: dict, seed: int, patience: float = 1) -> dict:
        """What one run of the check gives: its steps' results, the files written and the files asked about."""
        self.port = 0
        self.limit = patience * check.get("timeout", self.settings.get("step_timeout", 10))
        self.env = self.environment(seed)
        given = check.get("files", {})
        try:
            for name, text in given.items():
                path = self.place(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.is_symlink():  # writing through it would change the file it leads to, outside the copy
                    path.unlink()
                path.write_text(text, encoding="utf-8")
            before, home_before = snapshot(self.project, self.noise), snapshot(self.home, HOME_NOISE)
            clock = datetime.now(UTC)
            steps = self.run_steps(check["step"])
            self.stop_all()
            words = json.dumps([given, check["step"]], ensure_ascii=False)
            return self.read(check, steps, before, home_before, words, clock)
        finally:
            self.stop_all()
            self.restore()

    def place(self, name: str) -> Path:
        return inside(self.home, name[2:]) if name.startswith("~/") else inside(self.project, name)

    def run_steps(self, steps: list[dict]) -> list[dict]:
        results: list[dict] = []
        while len(results) < len(steps):
            step = steps[len(results)]
            if "python" in step:
                together = [step["python"]]
                for later in steps[len(results) + 1:]:
                    if "python" not in later:
                        break
                    together.append(later["python"])
                results += self.python(together)
            elif "request" in step:
                results.append(self.request(step))
            else:
                results.append(self.command(step["run"], step.get("stdin")))
        return results

    def start(self, command: list[str], stdin: str | None, out: Path, err: Path) -> subprocess.Popen:
        given = self.tmp.parent / "stdin"
        given.write_text(stdin or "", encoding="utf-8")
        with given.open("rb") as source, out.open("wb") as to, err.open("wb") as errors:
            process = subprocess.Popen(command, cwd=self.project, env=self.env, stdin=source, stdout=to, stderr=errors,
                                       start_new_session=True)
        self.started.append(process)
        return process

    def wait(self, process: subprocess.Popen, *outputs: Path) -> int | str:
        end = time.monotonic() + self.limit
        while True:
            now = time.monotonic()
            if now >= self.deadline:
                raise OutOfTime
            try:
                code = process.wait(max(0.01, min(0.5, end - now, self.deadline - now)))
                return 128 - code if code < 0 else code
            except subprocess.TimeoutExpired:
                if time.monotonic() >= end or any(path.stat().st_size > RUNAWAY for path in outputs):
                    return "timeout"

    def command(self, command: str | list[str], stdin: str | None) -> dict:
        out, err = self.tmp.parent / "out", self.tmp.parent / "err"
        code = self.wait(self.start(["/bin/sh", "-c", command] if isinstance(command, str) else command, stdin, out,
                                    err), out, err)
        if code == "timeout":
            self.stop_all()
        return {"exit": code, "out": self.output(out), "err": self.output(err)}

    @staticmethod
    def output(path: Path) -> str:
        with path.open("rb") as handle:
            data = handle.read(TEXT_LIMIT + 1)
            if len(data) > TEXT_LIMIT:
                return digest_mark(data + handle.read(RUNAWAY))
        return data.decode("utf-8", "replace").replace("\r\n", "\n")

    def python(self, sources: list[str]) -> list[dict]:
        ask, answer = self.tmp.parent / "steps.json", self.tmp.parent / "results.json"
        ask.write_text(json.dumps(sources), encoding="utf-8")
        answer.unlink(missing_ok=True)
        program = self.settings.get("python") or "python3"
        done = self.command([*program.split(), str(HERE / "keep_python.py"), str(ask), str(answer)], None)
        results = json.loads(answer.read_text(encoding="utf-8")) if answer.exists() else []
        last = done["err"].strip().split("\n")[-1]
        why = "no answer in time" if done["exit"] == "timeout" else f"the process ended with {done['exit']}: {last}"
        return results + [{"out": "", "raises": why, "crash": True}] * (len(sources) - len(results))

    def serve(self) -> str:
        """Starts the project's server for this check. "" when it answers, else what went wrong."""
        command = self.settings.get("serve")
        if not command:
            return NO_SERVER
        self.port = self.settings.get("port", 0)
        if not self.port:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                self.port = probe.getsockname()[1]
        self.env = {**self.env, "PORT": str(self.port)}
        log = self.tmp.parent / "server"
        process = self.start(["/bin/sh", "-c", command], None, log, self.tmp.parent / "server-err")
        end = time.monotonic() + self.settings.get("serve_timeout", 20)
        while time.monotonic() < end:
            if time.monotonic() >= self.deadline:
                raise OutOfTime
            if process.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.5).close()
                return ""
            except OSError:
                time.sleep(0.02)
        said = (self.output(self.tmp.parent / "server-err").strip() or self.output(log).strip()).split("\n")[-1]
        ended = process.poll() is not None
        return f"the server {'stopped' if ended else 'does not answer on its port'}{': ' + said if said else ''}"

    def request(self, step: dict) -> dict:
        trouble = "" if self.port else self.serve()
        failed = {"status": 0, "type": "", "location": "", "crash": True}
        if trouble:
            self.port = 0
            return {**failed, "reply": trouble}
        method, _, target = step["request"].partition(" ")
        body = step.get("body")
        headers = dict(step.get("headers", {}))
        if body is not None and pretty_json(body) and "content-type" not in {name.lower() for name in headers}:
            headers["Content-Type"] = "application/json"
        seconds = max(0.01, min(self.limit, self.deadline - time.monotonic()))
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds)
        try:
            response, data = whole_reply(connection, seconds, method, target,
                                         body.encode() if body is not None else None, headers)
        except (OSError, http.client.HTTPException) as error:
            if time.monotonic() >= self.deadline:
                raise OutOfTime from error
            why = LATE_REPLY if isinstance(error, TimeoutError) else f"no reply: {type(error).__name__}: {error}"
            return {**failed, "reply": why}
        finally:
            connection.close()
        if len(data) > REPLY_LIMIT:
            return {**failed, "reply": f"the reply is longer than {REPLY_LIMIT} bytes"}
        try:
            text = data.decode() if len(data) <= TEXT_LIMIT else digest_mark(data)
        except UnicodeDecodeError:
            text = digest_mark(data)
        return {"status": response.status, "type": (response.getheader("Content-Type") or "").split(";")[0].strip(),
                "location": response.getheader("Location") or "", "reply": pretty_json(text) or text}

    def stop_all(self) -> None:
        for process in self.started:
            try:  # the whole group, also what the program left running in the background
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
        if self.started:
            kill_marked(f"TMPDIR={self.tmp}")
        self.started.clear()

    def read(self, check: dict, steps: list[dict], before: dict, home_before: dict, words: str,
             clock: datetime) -> dict:
        places = {}
        for path, name in ((self.project, "dir"), (self.home, "home"), (self.tmp, "tmp")):
            places[str(path.resolve())] = places[str(path)] = name
        if self.port:
            places[f":{self.port}"] = "port"

        def clean(text: str) -> str:
            text = marked(text, dict.fromkeys(self.secrets, "secret") | places, words, clock)
            return text.replace("<<port>>", ":<<port>>")

        for step in steps:
            if CRASH.search(step.get("err", "")):
                step["crash"] = True
            if "err" in step:
                step["err"] = plain_errors(step["err"])
            for key in ("out", "err", "reply", "raises", "location"):
                if key in step:
                    step[key] = clean(step[key])
        given = check.get("files", {})
        wrote, now = {}, {}
        for top, old, noise, prefix in ((self.project, before, self.noise, ""),
                                        (self.home, home_before, HOME_NOISE, "~/")):
            after = snapshot(top, noise)
            for name in {*old, *after}:
                if old.get(name, 0) == after.get(name, 0) or (old.get(name) or after.get(name)) is None:
                    continue
                shown = prefix + name
                if name not in after:
                    wrote[clean(shown)] = "<<removed>>"
                elif (text := file_text(top / name)) != self.earlier(shown, name, given):
                    wrote[clean(shown)] = clean(text) if not text.startswith("<<") else text
        for name in check.get("shown_files", {}):
            path = self.place(name)
            now[name] = self.hidden(file_text(path)) if path.is_file() else "(no such file)"
        return {"steps": steps, "wrote": wrote, "files": now}

    def earlier(self, shown: str, name: str, given: dict[str, str]) -> str | None:
        """What the file held before the check ran, None when there was none."""
        if shown in given:
            return given[shown]
        base = self.base / name
        return file_text(base) if not shown.startswith("~/") and os.path.lexists(base) else None

    def restore(self) -> None:
        self.fresh()
        now = snapshot(self.project, self.noise)
        for name in sorted(now.keys() - self.pristine.keys()):
            remove(self.project / name)
        for name in sorted(self.pristine):  # parents come first
            old = self.pristine[name]
            if name in now and now[name] == old:
                continue
            path = self.project / name
            if old is None:
                if name not in now or now[name] is not None:
                    remove(path)
                    path.mkdir(parents=True)
                continue
            remove(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.base / name, path, follow_symlinks=False)
            stat = path.lstat()
            self.pristine[name] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)


def build(job: dict, base: Path, top: Path, deadline: float) -> str:
    """Runs the project's build command in the base copy. "" when it passed, else the end of what it said."""
    command = job["settings"].get("build")
    if not command:
        return ""
    stage = Stage(top / "build", base, job["settings"], deadline, copy=False)
    stage.limit = job["settings"].get("build_timeout", 300)
    try:
        done = stage.command(command, None)
    finally:
        stage.stop_all()
    said = stage.hidden(done["err"].strip() + "\n" + done["out"].strip()).strip().replace(str(base) + "/", "")
    return "" if done["exit"] == 0 else f"`{command}` ended with {done['exit']}\n" + "\n".join(said.split("\n")[-15:])


def judged(check: dict, seen: dict, settings: dict) -> list[dict]:
    days = (date.today() - date.fromisoformat(check["recorded"])).days if "recorded" in check else 0
    return judge(check, seen, days, tuple(settings.get("ignore", ())))


def replay(job: dict, emit: Callable[[dict], None]) -> None:
    """Runs the job's checks and emits one result each; a check without a result was not reached in time.

    With `times` 0 a check runs once, and up to `retries` times more while it differs; else it runs `times` times. Its
    result holds what the `runs` gave and no verdict: that is for the caller, whom the code under test cannot reach.
    """
    base, top = Path(job["base"]).resolve(), Path(job["work"]).resolve()
    settings, checks, times = job["settings"], job["checks"], job.get("times", 0)
    deadline = time.monotonic() + job.get("budget", 1e6)
    try:
        trouble = build(job, base, top, deadline)
    except OutOfTime:
        return
    if trouble:
        emit({"build": trouble})
        return
    waiting: SimpleQueue = SimpleQueue()
    for check in checks:
        for seed in range(times or 1):
            waiting.put((check, seed))
    runs: dict[str, list] = {check["id"]: [] for check in checks}
    lock = threading.Lock()
    stop = threading.Event()

    def until_same(stage: Stage, check: dict) -> list[dict]:
        tried: list[dict] = []
        while len(tried) <= job.get("retries", 2):
            tried.append(stage.run_check(check, len(tried), patience=2 if tried else 1))
            if not judged(check, tried[-1], settings) or len(tried) > 1 and any(
                    step.get("exit") == "timeout" or step.get("reply") == LATE_REPLY for step in tried[-1]["steps"]):
                break  # the same, or not even with the longer wait
        return tried

    def work(number: int) -> None:
        stage = None
        try:
            while not stop.is_set() and time.monotonic() < deadline:
                try:
                    check, seed = waiting.get_nowait()
                except Empty:
                    return
                stage = stage or Stage(top / f"copy-{number}", base, settings, deadline)
                try:
                    if not times:
                        result = {"id": check["id"], "runs": until_same(stage, check)}
                        with lock:
                            emit(result)
                        continue
                    seen = stage.run_check(check, seed)
                except (ValueError, OSError) as error:  # one check that cannot run must not keep the others from it
                    result = {"id": check["id"], "error": str(error)}
                    with lock:
                        emit(result)
                    continue
                with lock:
                    runs[check["id"]].append(seen)
                    if len(runs[check["id"]]) == times:
                        emit({"id": check["id"], "runs": runs[check["id"]]})
        except OutOfTime:
            return

    # each one more needs a copy of the project, which in a large one takes longer than it saves
    files = sum(state is not None for state in snapshot(base, ()).values())
    worth = 1 + waiting.qsize() * FILES_PER_CHECK // max(files, 1)
    several = 1 if settings.get("port") else min(4, os.cpu_count() or 1, waiting.qsize(), worth)
    with ThreadPoolExecutor(max(1, several)) as pool:
        workers = [pool.submit(work, number) for number in range(several)]
        try:
            wait_for(workers, return_when=FIRST_EXCEPTION)
        finally:
            stop.set()
    for worker in workers:
        worker.result()


def main() -> None:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    job["settings"] = {"path": os.environ.get("PATH", os.defpath), "home": os.environ.get("HOME", "/"),
                       **job["settings"]}

    def emit(result: dict) -> None:  # packed, as the sandbox passes on a limited amount of output
        print(base64.b64encode(zlib.compress(json.dumps(result).encode())).decode(), flush=True)

    replay(job, emit)


if __name__ == "__main__":
    main()
