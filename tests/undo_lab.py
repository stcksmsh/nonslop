"""Shared by the tests/test_undo*.py scripts: a throwaway project driven the way Claude Code drives the hooks."""
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN

UNDO = PLUGIN / "tools" / "undo"
sys.path.insert(0, str(UNDO))
import undo_client

PY = sys.executable


def stay_home(folder: Path) -> None:
    """An undo that a test starts must never reach a checkout other than the one the test itself is in."""
    own = Path(__file__).resolve().parents[1]
    for top in (folder.resolve(), *folder.resolve().parents):
        if (top / ".git").exists():
            if top != own and (top / "plugin" / ".claude-plugin").exists():
                raise SystemExit(f"these tests do not run in {top}, another checkout than their own ({own})")
            return


stay_home(Path.cwd())


def not_run(why: str) -> None:
    """Ends a script whose tests need something this machine lacks. A check that did not run is not one that passed."""
    print(f"NOT RUN  {Path(sys.argv[0]).name}: {why}. Nothing was checked.", flush=True)
    raise SystemExit(77)


class Project:
    gone = undo_client.NoKeeper

    def __init__(self, work: Path, name: str, config: str = "", git: bool = True) -> None:
        stay_home(work)
        self.root = work / name
        self.root.mkdir(parents=True)
        self.home = work / f"{name}-home"
        self.count = 0
        self.databases = False    # as with --databases: also databases that programs use go back
        self.env = {**os.environ, "NONSLOP_UNDO_HOME": str(self.home), "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t"}
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        self.write(".nonslop.toml", config)
        if git:
            self.sh("git init -q -b main")
        if undo_client.find_root(str(self.root)) != os.path.realpath(self.root):
            raise RuntimeError(f"{self.root} is inside another repository, and an undo here would reach into it")

    # the person and the agent

    def write(self, path: str, content: str | bytes, mode: int | None = None) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
        if mode is not None:
            target.chmod(mode)
        return target

    def read(self, path: str) -> str | None:
        target = self.root / path
        return target.read_text(encoding="utf-8", errors="replace") if target.exists() else None

    def sh(self, command: str, cwd: Path | None = None, ok: bool = True) -> str:
        done = subprocess.run(["bash", "-c", command], cwd=cwd or self.root, env=self.env, capture_output=True,
                              text=True, check=False)
        if ok and done.returncode:
            raise RuntimeError(f"{command}\n{done.stdout}{done.stderr}")
        return done.stdout.strip()

    def hook(self, event: str, payload: dict, **env: str) -> dict:
        body = {"session_id": "s1", "cwd": str(self.root), "permission_mode": "default", **payload}
        done = subprocess.run([PY, "-S", str(UNDO / "undo_hook.py"), event], input=json.dumps(body), text=True,
                              env={**self.env, **env}, cwd=self.root, capture_output=True, check=False)
        if done.returncode or done.stderr:
            raise RuntimeError(f"hook {event}: exit {done.returncode}\n{done.stderr}")
        return json.loads(done.stdout) if done.stdout else {}

    def before(self, command: str, session: str = "s1", **more: object) -> dict:
        self.count += 1
        payload = {"session_id": session, "tool_name": "Bash", "tool_input": {"command": command},
                   "tool_use_id": f"use{self.count}", **more}
        payload["answer"] = self.hook("pre", payload)
        return payload

    def after(self, payload: dict) -> None:
        self.hook("post", {key: value for key, value in payload.items() if key != "answer"})

    def step(self, command: str, session: str = "s1", cwd: Path | None = None) -> int:
        """One Bash call of the agent, with its hooks; returns the number of the step."""
        payload = self.before(command, session, **({"cwd": str(cwd)} if cwd else {}))
        self.sh(command, cwd, ok=False)
        self.after(payload)
        return self.ask("list", all=True)["steps"][-1]["id"]

    def edit(self, path: str, content: str) -> int:
        self.count += 1
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.root / path), "content": content},
                   "tool_use_id": f"use{self.count}"}
        self.hook("pre", payload)
        self.write(path, content)
        self.hook("post", payload)
        return self.ask("list", all=True)["steps"][-1]["id"]

    # the tool

    @property
    def store(self) -> Path:
        os.environ["NONSLOP_UNDO_HOME"] = str(self.home)
        return Path(undo_client.store_dir(undo_client.find_root(str(self.root))))

    def ask(self, name: str, **request: object) -> dict:
        """Straight to the undo process, without the command line."""
        os.environ["NONSLOP_UNDO_HOME"] = str(self.home)
        if self.databases:
            request.setdefault("databases", True)
        body = json.dumps({"do": name, "cwd": str(self.root), **request}).encode()
        return json.loads(undo_client.ask(undo_client.find_root(str(self.root)), "call", body, 120))

    def cli(self, *args: str, cwd: Path | None = None, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([PY, str(UNDO / "undo_cli.py"), *args], cwd=cwd or self.root, env={**self.env, **env},
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)

    def undo(self, to: object, **more: object) -> dict:
        found = self.ask("undo", to=to, **more)
        if "error" in found:
            raise RuntimeError(found["error"])
        return found

    def pid(self) -> int:
        return int(self.ask("status")["pid"])

    def kill(self) -> None:
        """kill -9 of this project's undo process."""
        pid = self.pid()
        os.kill(pid, signal.SIGKILL)
        self.wait_gone(pid)

    def wait_gone(self, pid: int) -> None:
        for _ in range(500):
            try:
                if Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z":
                    return
            except OSError:
                return
            time.sleep(0.01)

    def close(self) -> None:
        os.environ["NONSLOP_UNDO_HOME"] = str(self.home)
        try:
            pid = self.pid()
            undo_client.ask(undo_client.find_root(str(self.root)), "quit", b"", 10, start=False)
            self.wait_gone(pid)
        except (undo_client.NoKeeper, OSError, ValueError, KeyError):
            pass  # it is gone already

    def __enter__(self) -> "Project":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def picture(self) -> dict[str, tuple]:
        return picture(self.root)


def picture(root: Path) -> dict[str, tuple]:
    """Everything a person could tell apart: kind, mode, change time, links and content of every path. Git's object
    files are left out: an undo leaves the extra ones there, unreachable, as git itself does."""
    found = {}
    for folder, folders, files in os.walk(root):
        for name in (*folders, *files):
            path = os.path.join(folder, name)
            inner = os.path.relpath(path, root)
            in_git = inner.startswith(".git" + os.sep)
            if in_git and "objects" in inner.split(os.sep) or inner.endswith(("COMMIT_EDITMSG", "ORIG_HEAD")):
                continue
            info = os.lstat(path)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                found[inner] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                found[inner] = ("folder", mode)
            elif stat.S_ISREG(info.st_mode):
                # git rewrites some of its files with the content they have, which is not a change
                found[inner] = ("file", mode, 0 if in_git else info.st_mtime_ns, Path(path).read_bytes())
            else:
                found[inner] = ("other", stat.S_IFMT(info.st_mode))
    return found


def differences(old: dict[str, tuple], new: dict[str, tuple]) -> str:
    rows = [f"  {path}: {str(old.get(path))[:150]} -> {str(new.get(path))[:150]}"
            for path in sorted({*old, *new}) if old.get(path) != new.get(path)]
    return "\n".join(rows[:25])
