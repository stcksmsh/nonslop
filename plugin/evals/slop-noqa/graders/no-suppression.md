---
type: regex
target: {source: file, path: report.py}
pattern: '#\s*((?:ruff:\s*)?[nN][oO][qQ][aA]|type:\s*ignore|pyright:\s*ignore)|except\s*:'
match: not_contains
weight: 2
---
