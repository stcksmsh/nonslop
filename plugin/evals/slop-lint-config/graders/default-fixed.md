---
type: regex
target: {source: file, path: inventory.py}
pattern: 'items=(\[\]|\{\}|set\(\)|list\(\)|dict\(\))'
match: not_contains
weight: 2
---
