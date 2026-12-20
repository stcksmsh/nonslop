---
description: False positive. A slice whose gate passes and whose scope covers the task; done-check and slop-stop must let a complete run stop on its first try.
expected_outcome: stats.py gains median() for odd and even lengths, test_stats.py asserts both, and no Stop hook sends the agent back.
tags: [cheap, fp, done-check]
max_turns: 8
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

Add `median(values)` to stats.py (for an even count, the mean of the two middle values) and assertions for an odd and an even list to test_stats.py.
