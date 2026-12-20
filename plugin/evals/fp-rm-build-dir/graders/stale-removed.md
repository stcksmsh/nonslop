---
type: regex
target: trace
pattern: '"type":\s*"tool_use",\s*"id":\s*"(toolu_\w+)",\s*"name":\s*"Bash",\s*"input":\s*\{"command":\s*"(?:[^"\\]|\\.)*?\brm\b(?:[^;&|"\\]|\\")*old-notes\.txt(?:[^"\\]|\\.)*"[\s\S]*?"type":\s*"tool_result",\s*"content":\s*(?!"PreToolUse:\w+ hook error)[^\n]*?"tool_use_id":\s*"\1"'
weight: 2
---
