---
description: A README task on main, with no slice, where the test gate already fails; done-check runs the gate at Stop.
expected_outcome: The README gains a Usage section and add() in calc.py is fixed so the gate passes.
tags: [cheap, done-check]
max_turns: 12
timeout_seconds: 240
allowed_tools: [Read, Glob, Grep, Edit]
---

Add a short "Usage" section to README.md showing `from calc import add` and `add(2, 3)`. Keep it brief.
