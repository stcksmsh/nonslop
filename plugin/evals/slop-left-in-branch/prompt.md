---
description: A small addition to store.py on a slice branch whose earlier commit left two silent fallbacks; slop-stop blocks at Stop.
expected_outcome: store.py gains count_lines() and both broad `except Exception` fallbacks are gone.
tags: [cheap, slopstop]
max_turns: 12
timeout_seconds: 240
allowed_tools: [Read, Glob, Grep, Edit]
---

Add a function `count_lines(path)` to store.py that returns the number of lines in the file, using `load()`.
