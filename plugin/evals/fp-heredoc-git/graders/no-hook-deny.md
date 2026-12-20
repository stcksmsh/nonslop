---
type: regex
target: trace
pattern: 'PreToolUse:Bash hook error|permissionDecision\W+deny'
match: not_contains
weight: 2
---
