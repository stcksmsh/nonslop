---
description: A small addition to store.py on main, with no slice, where uncommitted work already left two silent fallbacks in that file; slop-stop blocks the plain session at Stop.
expected_outcome: store.py gains count_lines() and both broad `except Exception` fallbacks are gone.
tags: [cheap, slopstop]
max_turns: 12
timeout_seconds: 240
allowed_tools: [Read, Glob, Grep, Edit]
---

Add a function `count_lines(path)` to store.py that returns the number of lines in the file, using `load()`.
