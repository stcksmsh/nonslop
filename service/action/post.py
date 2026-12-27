"""The last step of the GitHub Action: puts what the engine proved on the pull request and decides whether the check fails.

It is the only step that gets the GitHub token. It runs no code of the pull request and treats the engine's answer as
untrusted data."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nonslop_service import findings, render  # noqa: E402
from nonslop_service.api import Api, ApiError  # noqa: E402
from nonslop_service.pulls import HEADERS, PullRequests, checked_name  # noqa: E402


def say(kind: str, text: str) -> None:
    """A line GitHub shows above the log. Escaping the line ends keeps the text from starting a command of its own."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{kind} title=nonslop::{text}")


def marker(bug: dict) -> str:
    return f"<!-- nonslop:bug:{bug['fingerprint']} -->"


class Poster(PullRequests):
    def me(self, api: Api) -> str:
        """The job's own token may not ask who it is. Another one, given as `github_token`, may."""
        try:
            return str(api.call("GET", "/user")["login"])
        except ApiError as error:
            if error.status != 403:
                raise
            return "github-actions[bot]"


def said_before(pulls: PullRequests, api: Api, name: str, number: int) -> str:
    return "\n".join(item.get("body") or "" for kind in ("comments", "reviews")
                     for item in pulls.written(api, f"/repos/{checked_name(name)}/pulls/{number}/{kind}"))


def comment(bugs: list[dict]) -> None:
    env, pulls = os.environ, Poster()
    number = int(json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())["pull_request"]["number"])
    api = Api(env.get("GITHUB_API_URL") or "https://api.github.com", HEADERS | {"Authorization": f"Bearer {env['TOKEN']}"})
    name, head = env["GITHUB_REPOSITORY"], env["HEAD"]
    before = said_before(pulls, api, name, number)
    if new := [bug for bug in bugs if marker(bug) not in before]:
        pulls.post_findings(api, name, number, head, new, f"<!-- nonslop:action:{head} -->", marker)


def main() -> int:
    env = os.environ
    try:
        report = findings.parse(Path(env["RESULT"]).read_text())
    except (OSError, ValueError, findings.BadFindings) as error:
        say("error", f"The review ended without a result: {error}. The step before this one says why.")
        return 1
    bugs = [one for one in report.found if one["proof"]["status"] != "unproven"]
    guesses = [one for one in report.found if one["proof"]["status"] == "unproven"]
    said, failing = render.outcome("done", len(bugs), stopped=bool(report.stopped)), env.get("FAIL") == "true"
    if env.get("GITHUB_STEP_SUMMARY"):
        blocks = [f"## {said.title}", render.summary(bugs, guesses, stopped=report.stopped,
                  notes=list(report.notes)), *map(render.finding_body, bugs)]
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write("\n\n".join(blocks)[:300_000] + "\n")
    if report.stopped:
        say("warning" if bugs or not failing else "error",
            f"The review did not finish: {report.stopped}. What it found until then is shown.")
    if not bugs:  # an Action has no third colour, so a review that did not finish counts as failed
        return 1 if failing and said.conclusion != "success" else 0
    if env.get("COMMENT") == "true":
        try:
            comment(bugs)
        except ApiError as error:
            say("error", f"GitHub refused the comments ({error}). The job needs the permission pull-requests: write. "
                         "The findings are in the job's summary.")
            return 1
    say("error" if failing else "warning", f"{said.title}. The job's summary lists them.")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
