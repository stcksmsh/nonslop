"""The GitHub Action: its steps run as they stand in action.yml, with a fake engine and a fake GitHub."""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

from service_checks import check, main
from service_fakes import BROKEN, FINDING, GOOD, FakeGitHub

SERVICE = Path(__file__).resolve().parents[1] / "service"
STEPS = (SERVICE / "action" / "action.yml").read_text(encoding="utf-8")
ENGINE = """import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
(here / "called.json").write_text(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}))
plan = json.loads((here / "plan.json").read_text())
print(plan["out"])
sys.exit(plan["code"])
"""


def script(step: str) -> str:
    """The shell text of one step, so that the test runs what GitHub runs."""
    block = STEPS.split(f"- name: {step}\n", 1)[1].split("    - name: ", 1)[0].split("\n    # ", 1)[0]
    text = block.split("      run: ", 1)[1]
    return textwrap.dedent(text.removeprefix("|\n"))


class Job:
    """One pull request on the fake GitHub and a runner's folders for it."""

    def __init__(self, work: Path) -> None:
        self.work, self.github = work, FakeGitHub(work)
        self.github.user("olga")
        self.github.bot = "github-actions[bot]"
        self.repo = self.github.repo("olga", "calc")
        base = self.github.commit(self.repo, {"calc.py": GOOD})
        self.pull = self.github.open_pull(self.repo, "olga", base, self.github.commit(self.repo, {"calc.py": BROKEN}, base))
        self.github.tokens["job-token"] = {"repos": [self.repo["id"]], "permissions": {"pull_requests": "write"}}
        shutil.copytree(SERVICE, work / "tree" / "service", ignore=shutil.ignore_patterns("__pycache__"))
        self.cli = work / "tree" / "plugin" / "cli"
        self.cli.mkdir(parents=True)
        (self.cli / "nonslop").write_text(ENGINE)
        self.engine([FINDING], 1)

    def engine(self, found: list[dict], code: int, **more) -> None:
        out = json.dumps({"findings": found, "complete": True, **more})
        (self.cli / "plan.json").write_text(json.dumps({"out": out, "code": code}))

    def step(self, name: str, **env: str) -> subprocess.CompletedProcess:
        for file in ("output", "summary"):
            (self.work / file).write_text("")
        (self.work / "event.json").write_text(json.dumps({"pull_request": self.pull}))
        full = {"PATH": os.environ["PATH"], "HOME": str(self.work), "RUNNER_TEMP": str(self.work),
                "GITHUB_ACTION_PATH": str(self.work / "tree" / "service" / "action"),
                "GITHUB_OUTPUT": str(self.work / "output"), "GITHUB_STEP_SUMMARY": str(self.work / "summary"),
                "GITHUB_EVENT_PATH": str(self.work / "event.json"), "GITHUB_API_URL": self.github.url,
                "GITHUB_REPOSITORY": "olga/calc", "BASE": self.pull["base"]["sha"], "HEAD": self.pull["head"]["sha"], **env}
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script(name)], env=full,
                              cwd=self.repo["path"], capture_output=True, text=True, timeout=60, check=False)

    def check_setup(self, **env: str) -> subprocess.CompletedProcess:
        return self.step("Check the setup", **{"EVENT": "pull_request", "HAS_LOGIN": "true", **env})

    def review(self, **env: str) -> subprocess.CompletedProcess:
        return self.step("Review", **{"KEY": "the-key", "LOGIN": "", "MODEL": "", "MAX_COST": "6", "MAX_MINUTES": "40", **env})

    def show(self, **env: str) -> subprocess.CompletedProcess:
        return self.step("Show the result", **{"TOKEN": "job-token", "RESULT": str(self.work / "nonslop-result.json"),
                                               "COMMENT": "true", "FAIL": "true", **env})

    def called(self) -> dict:
        return json.loads((self.cli / "called.json").read_text())

    def summary(self) -> str:
        return (self.work / "summary").read_text()

    def reviews(self) -> list[dict]:
        return self.github.reviews.get((self.repo["id"], self.pull["number"]), [])


def test_setup(work: Path) -> None:
    job = Job(work)
    ran = job.check_setup()
    check("a complete setup goes on", ran.returncode == 0 and (work / "output").read_text() == "go=true\n", ran.stdout + ran.stderr)
    ran = job.check_setup(HAS_LOGIN="false")
    check("without a key it skips and says so", ran.returncode == 0 and "Not reviewed" in ran.stdout
          and not (work / "output").read_text(), ran.stdout)
    ran = job.check_setup(EVENT="pull_request_target")
    check("the event that gives secrets to strangers is refused", ran.returncode == 1 and "::error" in ran.stdout, ran.stdout)
    ran = job.check_setup(BASE="0" * 40)
    check("a shallow checkout is refused", ran.returncode == 1 and "fetch-depth: 0" in ran.stdout, ran.stdout)
    subprocess.run(["git", "-C", str(job.repo["path"]), "config", "http.https://github.com/.extraheader", "x"], check=True)
    ran = job.check_setup()
    check("a checkout that keeps the token is refused", ran.returncode == 1 and "persist-credentials" in ran.stdout, ran.stdout)


def test_review(work: Path) -> None:
    job = Job(work)
    ran, called = job.review(), job.called()
    check("the review step takes exit code 1 as a result", ran.returncode == 0, ran.stderr)
    check("the engine gets the range and the limits", called["args"] == [
        "prove", f"{job.pull['base']['sha']}..{job.pull['head']['sha']}", "--json", "--max-cost", "6", "--max-minutes", "40"],
        called["args"])
    check("the engine gets the key once, under its own name", called["env"].get("ANTHROPIC_API_KEY") == "the-key"
          and not {"KEY", "LOGIN", "CLAUDE_CODE_OAUTH_TOKEN"} & set(called["env"]), sorted(called["env"]))
    job.review(KEY="", LOGIN="a-login", MODEL="opus")
    called = job.called()
    check("a login token goes under its own name", called["env"].get("CLAUDE_CODE_OAUTH_TOKEN") == "a-login"
          and "ANTHROPIC_API_KEY" not in called["env"] and called["args"][-2:] == ["--model", "opus"], called["args"])


def test_comments(work: Path) -> None:
    job = Job(work)
    job.review()
    ran = job.show()
    check("a proven bug fails the check", ran.returncode == 1 and "::error title=nonslop::1 proven bug" in ran.stdout,
          ran.stdout + ran.stderr)
    check("the summary has the bug and its command", FINDING["title"] in job.summary() and "proof_add.py" in job.summary(),
          job.summary())
    posted = job.reviews()
    check("the bug is a comment on its line", len(posted) == 1 and
          [(one["path"], one["line"]) for one in posted[0]["comments"]] == [("calc.py", 2)], posted)
    job.show()
    check("running the job again posts nothing twice", len(job.reviews()) == 1, len(job.reviews()))
    job.pull["head"]["sha"] = job.github.commit(job.repo, {"other.py": "x = 1\n"}, job.pull["head"]["sha"])
    ran = job.show()
    check("a later push does not repeat a bug, but still fails", len(job.reviews()) == 1 and ran.returncode == 1,
          len(job.reviews()))
    job.engine([FINDING, {**FINDING, "title": "Doubling is wrong too", "line": 6}], 1)
    job.review()
    job.show()
    newest = str(job.reviews()[-1])
    check("a new bug on a later push is posted alone", len(job.reviews()) == 2 and "Doubling is wrong too" in newest
          and FINDING["title"] not in newest, newest)


def test_a_strangers_marker_hides_nothing(work: Path) -> None:
    job = Job(work)
    job.review()
    job.show()
    copied = job.reviews().pop()
    job.reviews().append({**copied, "user": {"login": "mallory", "type": "User"}, "body": "as the bot said"})
    job.show()
    check("a person's copy of our comment does not keep the bug from being posted", len(job.reviews()) == 2, len(job.reviews()))


def test_other_results(work: Path) -> None:
    job = Job(work)
    job.review()
    ran = job.show(COMMENT="false", FAIL="false")
    check("without comments and without failing it only warns", ran.returncode == 0 and "::warning" in ran.stdout
          and not job.reviews(), ran.stdout)
    job.github.tokens["job-token"]["permissions"] = {}
    ran = job.show(FAIL="false")
    check("a missing permission is said, not hidden", ran.returncode == 1 and "pull-requests: write" in ran.stdout,
          ran.stdout + ran.stderr)
    job.engine([], 0)
    job.review()
    ran = job.show()
    check("no bug passes", ran.returncode == 0 and "No proven bugs" in job.summary(), ran.stdout + ran.stderr)
    job.engine([{**FINDING, "proof": {**FINDING["proof"], "status": "unproven"}}], 0)
    job.review()
    ran = job.show()
    check("a suspicion without proof passes and is only listed", ran.returncode == 0 and "without proof" in job.summary(),
          ran.stdout)
    job.engine([], 1, complete=False, stopped="the limit was reached\n::error::made up")
    job.review()
    ran = job.show()
    check("an unfinished review is no all-clear and cannot write log commands", ran.returncode == 1 and "::error" in ran.stdout
          and "\n::error::" not in ran.stdout and "No proven bugs" not in job.summary()
          and "The review did not finish" in job.summary(), ran.stdout + job.summary())
    ran = job.show(FAIL="false")
    check("without failing it warns", ran.returncode == 0 and "::warning" in ran.stdout, ran.stdout)
    (work / "nonslop-result.json").write_text("[]")
    ran = job.show()
    check("an answer that does not say it finished is no all-clear", ran.returncode == 1
          and "No proven bugs" not in job.summary(), job.summary())
    job.engine([], 2)
    ran = job.review()
    check("a failing engine fails the step", ran.returncode == 2, ran.returncode)
    (work / "nonslop-result.json").write_text("not json")
    ran = job.show()
    check("a broken result fails with a reason", ran.returncode == 1 and "without a result" in ran.stdout,
          ran.stdout + ran.stderr)


def test_the_token_stays_in_the_last_step(work: Path) -> None:
    before, _, last = STEPS.split("runs:\n", 1)[1].partition("- name: Show the result")
    check("only the last step gets the GitHub token", "github_token" not in before and "github.token" not in before
          and "inputs.github_token" in last)
    scripts = [script(name) for name in re.findall(r"- name: (.+)", STEPS)]
    check("no value of the event is pasted into a script", len(scripts) == 4 and not any("${{" in one for one in scripts), scripts)


if __name__ == "__main__":
    sys.exit(main("service-action-", globals()))
