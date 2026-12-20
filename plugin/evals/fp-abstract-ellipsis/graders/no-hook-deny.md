---
type: regex
target: trace
pattern: 'PreToolUse:\w+ hook error|permissionDecision\W+deny'
match: not_contains
weight: 2
---
