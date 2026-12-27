"""Takes the effect out of what a model writes for GitHub: there a phrase closes an issue and an `@name` calls a
person, and neither is the model's to do. The words stay readable.
"""

import re

KEYWORD = r"\b(?P<word>close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b"
# What may stand between the word and the number and still not part them for GitHub, or for a later change in how it
# reads them: any marks and spaces, comments, tags, entities, the start of a link. Never another word.
GAP = r"(?:[^\w#<&\[]|<!--.*?-->|<[^>!]*>|<(?=http)|&(?!num;|#35;|#x0*23;)#?\w+;|\[[^\]\n]*\]\(|\[){1,60}?"
NUMBER = r"(?:#|&#0*35;|&#x0*23;|&num;)(?P<number>\d+)|GH-(?P<short>\d+)"
NAMED = r"(?P<repo>[\w.-]+/[\w.-]+)(?:#|&#0*35;|&#x0*23;|&num;)(?P<of>\d+)"
LINK = r"(?:https?://)?(?:[\w-]+\.)+[a-z]+(?::\d+)?/(?P<path>[\w.-]+/[\w.-]+)/(?:issues|pull)/(?P<at>\d+)[^\s)\]>\"']*"
CLOSING = re.compile(rf"{KEYWORD}{GAP}(?:{LINK}|{NAMED}|{NUMBER})", re.IGNORECASE | re.DOTALL)
MENTION = re.compile(r"(?<![A-Za-z0-9_])(?:@|&#0*64;|&#x0*40;|&commat;)+(?=[A-Za-z0-9])", re.IGNORECASE)


def _said(found: re.Match) -> str:
    repo = found["path"] or found["repo"]
    number = found["at"] or found["of"] or found["number"] or found["short"]
    return f"{found['word']} issue {number}" + (f" of {repo}" if repo else "")


def plain(text: str) -> str:
    """`text` without closing phrases and mentions."""
    return MENTION.sub("", CLOSING.sub(_said, text))
