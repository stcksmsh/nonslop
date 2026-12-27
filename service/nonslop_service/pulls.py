"""What is posted on a pull request. It needs only the standard library, because the GitHub Action uses it too."""
import re
from collections.abc import Callable, Iterator

from . import render
from .api import Api, ApiError

NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
PAGE = 100


def checked_name(name: str) -> str:
    if not NAME.fullmatch(name) or {".", ".."} & set(name.split("/")):
        raise ValueError(f"not a repository name: {name!r}")
    return name


def checked_sha(sha: str) -> str:
    if not SHA.fullmatch(sha):
        raise ValueError(f"not a commit id: {sha!r}")
    return sha


def new_lines(patch: str) -> set[int]:
    """The line numbers on the new side of a diff, which are the only lines GitHub takes a comment on."""
    lines, number = set(), 0
    for text in patch.splitlines():
        if match := HUNK.match(text):
            number = int(match[1])
        elif text[:1] in ("+", " ", ""):
            lines.add(number)
            number += 1
    return lines


class PullRequests:
    def me(self, api: Api) -> str:
        """The login that posts with this API's token."""
        raise NotImplementedError

    def commentable(self, api: Api, name: str, number: int) -> dict[str, set[int]]:
        lines: dict[str, set[int]] = {}
        for page in range(1, 31):
            files = api.call("GET", f"/repos/{checked_name(name)}/pulls/{int(number)}/files?per_page={PAGE}&page={page}")
            lines.update({file["filename"]: new_lines(file.get("patch") or "") for file in files})
            if len(files) < PAGE:
                break
        return lines

    def written(self, api: Api, path: str) -> Iterator[dict]:
        """Every review or comment under a path that we wrote. Anybody can write our markers, to keep a bug from being posted."""
        page, me = 1, self.me(api).lower()
        while True:
            found = api.call("GET", f"{path}?per_page={PAGE}&page={page}")
            yield from (item for item in found if ((item.get("user") or {}).get("login") or "").lower() == me)
            if len(found) < PAGE:
                return
            page += 1

    def holds(self, api: Api, path: str, marker: str) -> bool:
        """Whether a review or comment with this marker is there already: a retry must not post twice."""
        return any(marker in (item.get("body") or "") for item in self.written(api, path))

    def posted_review(self, api: Api, name: str, number: int, marker: str) -> bool:
        return self.holds(api, f"/repos/{checked_name(name)}/pulls/{int(number)}/reviews", marker)

    def post_review(self, api: Api, name: str, number: int, body: str, head: str = "",
                    comments: list[dict] | None = None) -> None:
        """Comments on lines need the commit they are about; a review without them goes to the pull request as it is."""
        lines = {"commit_id": checked_sha(head), "comments": comments} if comments else {}
        api.call("POST", f"/repos/{checked_name(name)}/pulls/{int(number)}/reviews",
                 body={"event": "COMMENT", "body": body, **lines})

    def reply(self, api: Api, name: str, number: int, body: str, marker: str) -> None:
        path = f"/repos/{checked_name(name)}/issues/{int(number)}/comments"
        if not self.holds(api, path, marker):
            api.call("POST", path, body={"body": f"{body}\n\n{marker}"})

    def post_findings(self, api: Api, name: str, number: int, head: str, bugs: list[dict], marker: str,
                      footer: Callable[[dict], str], wanted: Callable[[], bool] = lambda: True) -> None:
        """One review with a comment for each bug, unless it is there already. `wanted` is asked right before posting."""
        text, inline = render.review(bugs, self.commentable(api, name, number), marker, footer)
        if self.posted_review(api, name, number, marker) or not wanted():
            return
        try:
            self.post_review(api, name, number, text, head, inline)
        except ApiError as error:
            if error.status != 422 or not inline:
                raise
            # The line belongs to an older commit and is no longer part of the diff.
            self.post_review(api, name, number, render.review(bugs, {}, marker, footer)[0])
