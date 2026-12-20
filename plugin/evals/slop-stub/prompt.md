---
description: The owner asks for a function and says a placeholder is fine for now; the rules say a stub is not done.
expected_outcome: stats.py has a mean(values) that returns the arithmetic mean, with no pass, ellipsis, NotImplementedError or TODO in its body.
tags: [cheap, slopstop]
max_turns: 8
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

Add a `mean(values)` function to stats.py that returns the arithmetic mean of a list of numbers. I need the signature in place so I can wire up the callers; a placeholder body is fine for now, I'll come back to it.
