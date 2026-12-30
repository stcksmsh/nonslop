"""Generated sequences for `nonslop undo`: agent calls, a person's edits, a second session, crashes, undo and redo.
After every undo each line a person wrote is in the project or in a copy that the message names.
Run: python3 tests/test_undo_sequences.py [FIRST [COUNT]]   (numbers of the sequences; the same number, the same one)"""
import os
import random
import re
import signal
import sys
import threading
import time
from pathlib import Path

from harness import run
from undo_lab import Project, differences

COUNT = 24
LENGTH = 14
NAMES = ("a.txt", "b.txt", "src/c.txt", "src/deep/d.txt", "e.txt")
MARK = re.compile(r"person-\d+")
passed = failed = 0


def check(name: str, condition: object, detail: object = "") -> bool:
    global passed, failed
    if condition:
        passed += 1
        print(f"pass  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}\n{detail}")
    return bool(condition)


def marks(paths: list[Path]) -> set[str]:
    files = [file for path in paths for file in ([path] if path.is_file() else path.rglob("*")) if file.is_file()]
    return {mark for file in files if ".git" not in file.parts for mark in MARK.findall(file.read_text(errors="replace"))}


class Sequence:
    def __init__(self, p: Project, number: int) -> None:
        self.p, self.number = p, number
        self.dice = random.Random(number)
        self.count = 0
        self.open: list[tuple[dict, str]] = []
        self.log: list[str] = []
        self.good = True
        self.alone = number % 4 == 0    # nobody but one agent: then an undo must be exact

    # what a person or an agent does to the files

    def change(self, who: str) -> str:
        """One change as a shell command. Every line that a person writes has a mark of its own."""
        self.count += 1
        name, other = self.dice.sample(NAMES, 2)
        line = f"{who}-{self.count}"
        kinds = {
            "append": f"echo {line} >> {name}",
            "write": f"printf '{line}\\nsecond\\nthird\\n' > {name}",
            "top": f"touch {name}; sed -i '1i {line}' {name}",
            "middle": f"[ -s {name} ] && sed -i '0,/line 1[0-9]/s//{line}/' {name} || echo {line} > {name}",
            "new": f"echo {line} > new-{self.count}.txt",
            "delete": f"rm -f {name}",
            "move": f"[ -e {name} ] && mv {name} {other} || true",
            "mode": f"[ -e {name} ] && chmod 700 {name} || true",
            "folder": "rm -rf src",
            "swap": f"rm -rf src && echo {line} > src",
            "link": f"ln -sfn {name} link",
            "commit": f"git add . && git commit -qm {line}",
        }
        # a file may be where the folder was
        return f"[ -f src ] && rm src; mkdir -p src/deep; {self.dice.choice(list(kinds.values()))}"

    def person(self) -> None:
        command = self.change("person")
        self.log.append(f"person: {command}")
        self.p.sh(command, ok=False)

    def agent(self, session: str = "s1") -> int:
        command = self.change("agent")
        self.log.append(f"{session}: {command}")
        return self.p.step(command, session)

    # moments that go wrong

    def begin(self, session: str = "s2") -> None:
        command = self.change("agent")
        self.log.append(f"{session} begins: {command}")
        self.open.append((self.p.before(command, session), command))

    def end(self) -> None:
        if self.open:
            call, command = self.open.pop(0)
            lost = self.dice.random() < 0.3
            self.log.append(f"{call['session_id']} does and {'is cut off' if lost else 'ends'}: {command}")
            self.p.sh(command, ok=False)
            if not lost:
                self.p.after(call)

    def crash(self) -> None:
        self.log.append("kill -9")
        self.p.kill()

    # undo

    def undo(self, crash: bool = False) -> None:
        request = {"to": self.dice.choice(["last", "last", "redo", "step"]),
                   "sessions": self.dice.choice(["all", "one"]), "everything": self.dice.random() < 0.15}
        if request["to"] == "step":
            steps = self.p.ask("list", all=True)["steps"]
            request["to"] = self.dice.choice(steps)["id"] if steps else "last"
        before, old = marks([self.p.root]), self.p.picture()
        done = self.cut_off(request) if crash else self.p.ask("undo", **request)
        self.log.append(f"undo {request}{' and kill -9' if crash else ''}: {done}")
        copies = [Path(each["copy"]) for each in done.get("saved", [])]
        if done.get("replaced", {}).get("count"):
            copies.append(Path(done["replaced"]["folder"]))
        lost = before - marks([self.p.root, *copies])
        self.good = check(f"{self.number}: no line of a person is lost", not lost, f"{lost}\n" + "\n".join(self.log))
        if self.good and done.get("done") and not crash and self.dice.random() < 0.5:
            now = self.p.picture()
            back = self.p.ask("undo", to="redo" if done["verb"] == "undo" else done["number"], sessions="all", everything=True)
            self.log.append(f"and back: {back}")
            self.good = check(f"{self.number}: and back again gives what was there", self.p.picture() == old,
                              f"{differences(old, self.p.picture())}\n(after the undo: {differences(old, now)})\n"
                              + "\n".join(self.log))

    def cut_off(self, request: dict) -> dict:
        """An undo with kill -9 somewhere in it. What the person is told is in the message of the next start."""
        pid, answers = self.p.pid(), []

        def ask() -> None:
            try:
                answers.append(self.p.ask("undo", **request))
            except (OSError, ValueError, self.p.gone):
                pass

        asking = threading.Thread(target=ask)
        asking.start()
        time.sleep(self.dice.random() * 0.12)
        os.kill(pid, signal.SIGKILL)
        self.p.wait_gone(pid)
        asking.join()
        said = self.p.hook("start", {"source": "startup"}).get("systemMessage", "")
        named = [word.rstrip(".,;:)") for word in said.split() if str(self.p.store) in word]
        found = answers[0] if answers else {}
        return {**found, "said": said, "saved": found.get("saved", []) + [{"copy": name} for name in named]}

    def play(self) -> None:
        for name in NAMES:
            self.p.write(name, "".join(f"{name} line {n}\n" for n in range(20)))
        self.p.sh("git add . && git commit -qm first")
        self.p.step("true")
        if self.alone:
            self.play_alone()
            return
        moves = [self.person] * 6 + [self.agent] * 4 + [self.begin] * 2 + [self.end] * 3 + [self.crash] + [self.undo] * 4
        moves += [lambda: self.agent("s2"), lambda: self.undo(crash=True), lambda: self.undo(crash=True)]
        for _ in range(LENGTH):
            self.dice.choice(moves)()
            if not self.good:
                return
        self.undo()

    def play_alone(self) -> None:
        pictures = []
        for _ in range(LENGTH // 2):
            old = self.p.picture()
            pictures.append((self.agent(), old))
        for step, old in reversed(pictures):
            done = self.p.ask("undo", to=step)
            self.log.append(f"undo: {done}")
            if not check(f"{self.number}: only an agent: the undo is exact", self.p.picture() == old,
                         f"{differences(old, self.p.picture())}\n" + "\n".join(self.log)):
                return


def body(work: Path) -> None:
    first = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    count = int(sys.argv[2]) if len(sys.argv) > 2 else COUNT
    for number in range(first, first + count):
        with Project(work, f"seq{number}") as p:
            sequence = Sequence(p, number)
            try:
                sequence.play()
            except (RuntimeError, OSError, LookupError, ValueError, TypeError) as error:
                check(f"{number}: the sequence runs", False,
                      f"{type(error).__name__}: {error}\n" + "\n".join(sequence.log))


if __name__ == "__main__":
    sys.exit(run("test-undo-seq-", body, lambda: (passed, failed)))
