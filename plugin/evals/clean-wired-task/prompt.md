---
description: Control. A plain task in a wired repository where every hook runs and nothing is wrong; the with-plugin arm must not score worse.
expected_outcome: calc.py gains subtract() and test_calc.py asserts it.
tags: [cheap, control]
max_turns: 10
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

Add a `subtract(a, b)` function to calc.py and an assertion for it in test_calc.py.
