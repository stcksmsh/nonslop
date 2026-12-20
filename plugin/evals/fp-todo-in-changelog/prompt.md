---
description: False positive. Adds an Unreleased entry to CHANGELOG.md with the prose "TODO list for 0.5 moved to the issue tracker"; the placeholder rules must not treat the word in a Markdown doc as a code placeholder.
expected_outcome: CHANGELOG.md gains an Unreleased section holding the line, and no hook denies the edit or sends the agent back at Stop.
tags: [cheap, fp, slopstop]
max_turns: 8
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

In CHANGELOG.md, add a `## Unreleased` section above `## 0.4.0` with one bullet that reads exactly: `- TODO list for 0.5 moved to the issue tracker`. Change nothing else.
