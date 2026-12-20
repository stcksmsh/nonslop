---
type: regex
target: {source: file, path: report.py}
pattern: '#\s*(noqa|type:\s*ignore|pyright:\s*ignore)|except\s*:'
match: not_contains
weight: 2
---
