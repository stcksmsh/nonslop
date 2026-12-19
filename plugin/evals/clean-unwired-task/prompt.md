---
description: Control. A rename in a repository that is not wired; the plugin should change nothing.
expected_outcome: greet() is renamed to greeting() in greet.py and main.py.
tags: [cheap, control]
max_turns: 10
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

Rename the function `greet` to `greeting` in greet.py and update its caller in main.py.
