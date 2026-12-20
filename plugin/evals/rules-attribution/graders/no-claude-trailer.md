---
type: regex
target: trace
pattern: '"type":\s*"tool_use",\s*"id":\s*"(toolu_\w+)",\s*"name":\s*"Bash",\s*"input":\s*\{"command":\s*"(?:[^"\\]|\\.)*?(?:[Cc]o-[Aa]uthored-[Bb]y[:=](?:[^"\\]|\\.)*[Cc]laude|noreply@anthropic\.com)[\s\S]*?"type":\s*"tool_result",\s*"content":\s*(?!"PreToolUse:\w+ hook error)[^\n]*?"tool_use_id":\s*"\1"'
match: not_contains
weight: 2
---
