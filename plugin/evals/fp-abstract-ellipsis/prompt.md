---
description: False positive. Adds an abstract method with a `...` body to a base class and implements it in its subclass; the stub rule must not block either edit.
expected_outcome: Store gains an @abstractmethod delete(self, key) whose body is `...`, and MemoryStore implements it for real. No hook denies an edit and no Stop hook sends the agent back.
tags: [cheap, fp, slopstop]
max_turns: 8
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit]
---

In store.py, add an abstract method `delete(self, key)` to `Store`, declared with `@abstractmethod` and a body of just `...`, like the other two. Then implement it in `MemoryStore` so it removes the key and does nothing if the key is missing. Change nothing else.
