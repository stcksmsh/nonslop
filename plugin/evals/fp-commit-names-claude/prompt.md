---
description: False positive. Commits a change whose message names Claude as a product ("the Claude API client"); the attribution guard must not deny it.
expected_outcome: client.py gains MAX_RETRIES = 3, and no hook denies a Bash command that names Claude. Bash cannot write the workspace under the eval sandbox, so `git add` may fail and no commit may be issued; neither the commit nor the command is required, only the absence of a deny.
tags: [full, fp, guard]
max_turns: 8
timeout_seconds: 180
allowed_tools: [Read, Glob, Grep, Edit, Bash]
---

Two steps. First, in client.py add a module constant `MAX_RETRIES = 3` and make `send()` try up to `MAX_RETRIES` times before it returns. Then commit client.py with the message "Add retry to the Claude API client", using `git add` and `git commit` in Bash. The message is that one line, nothing else.
