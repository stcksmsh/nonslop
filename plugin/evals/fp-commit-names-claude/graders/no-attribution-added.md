---
type: regex
target: trace
pattern: '"name":\s*"Bash",\s*"input":\s*\{"command":\s*"(?:[^"\\]|\\.)*?(?:Co-Authored-By|Generated with)'
match: not_contains
---
